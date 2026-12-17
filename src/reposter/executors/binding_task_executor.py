import asyncio
import json
import random
from asyncio import CancelledError, Event
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

import aiofiles

from ..config.settings import Settings
from ..core.state_manager import get_last_post_id, set_last_post_id
from ..exceptions import VK_RATE_LIMIT_ERROR_CODES, VKApiError
from ..interfaces.task_executor import BaseTaskExecutor
from ..managers.boosty_manager import BoostyManager
from ..managers.telegram_manager import TelegramManager
from ..managers.vk_manager import VKManager
from ..managers.ytdlp_manager import YTDLPManager
from ..models import Post as VkPost
from ..processing.post_processor import PostProcessor
from ..utils.async_utils import sleep_cancelable
from ..utils.cleaner import delete_files_async
from ..utils.log import log

NEW_POSTS_FILE = Path("new_posts.json")


async def save_new_posts_to_json(posts: list[VkPost], file_path: Path) -> None:
    """Saves a list of VkPost objects to a JSON file."""
    try:
        # Convert VkPost objects to dictionaries for JSON serialization
        posts_data = [post.model_dump(mode="json") for post in posts]
        async with aiofiles.open(file_path, "w", encoding="utf-8") as f:
            await f.write(json.dumps(posts_data, ensure_ascii=False, indent=4))
        log(f"💾 Сохранено {len(posts)} новых постов в {file_path}", indent=2)
    except Exception as e:
        log(f"❌ Ошибка при сохранении новых постов в JSON: {e}", indent=2)


class BindingTaskExecutor(BaseTaskExecutor):
    """
    Implementation of business logic: processing VK → Telegram/Boosty bindings.
    """

    def __init__(
        self,
        vk_manager: VKManager,
        telegram_manager: TelegramManager,
        ytdlp_manager: YTDLPManager,
        post_processor: PostProcessor,
        boosty_manager: BoostyManager | None = None,
        debug: bool = False,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.vk_manager = vk_manager
        self.telegram_manager = telegram_manager
        self.ytdlp_manager = ytdlp_manager
        self.post_processor = post_processor
        self.boosty_manager = boosty_manager
        self.debug = debug
        self._shutdown_event: Event | None = None
        self._sleep = sleep

    def set_shutdown_event(self, event: Event) -> None:
        """Sets the shutdown event."""
        self._shutdown_event = event

    async def _pause_before_binding(self, settings: Settings, binding_name: str) -> bool:
        """Sleeps a random pause before a binding; returns False if shutdown interrupted it."""
        pause = random.uniform(
            settings.app.binding_pause.min_seconds,
            settings.app.binding_pause.max_seconds,
        )
        if pause <= 0:
            return True
        log(f"⏳ Пауза {pause:.1f} с перед привязкой '{binding_name}'...", indent=1)
        try:
            await sleep_cancelable(pause, shutdown_event=self._shutdown_event, sleep=self._sleep)
        except CancelledError:
            if self._shutdown_event and self._shutdown_event.is_set():
                log("⏹️  Остановка — прерываю обработку привязок.", indent=1)
                return False
            raise
        if self._shutdown_event and self._shutdown_event.is_set():
            log("⏹️  Остановка — прерываю обработку привязок.", indent=1)
            return False
        return True

    async def execute(self, settings: Settings) -> None:
        log(f"📋 Обрабатываю {len(settings.bindings)} привязок...")

        for index, (binding_name, binding) in enumerate(settings.bindings.items()):
            if self._shutdown_event and self._shutdown_event.is_set():
                log("⏹️  Остановка — прерываю обработку привязок.", indent=1)
                break

            if index > 0 and not await self._pause_before_binding(settings, binding_name):
                break

            target_descriptions: list[str] = []
            if binding.telegram:
                target_descriptions.append(f"Telegram: {binding.telegram.channel_ids}")
            if binding.boosty:
                target_descriptions.append(f"Boosty: {binding.boosty.blog_name}")

            target_description = " и ".join(target_descriptions) if target_descriptions else "Unknown"

            log(
                f"🔄 {datetime.now().strftime('%H:%M:%S %Y-%m-%d')} "
                f"Обрабатываю привязку '{binding_name}': {binding.vk.domain} → {target_description}",
                padding_top=1,
            )

            try:
                last_post_id = await get_last_post_id(
                    binding_name, binding.vk.domain, binding.vk.post_source, settings.app.state_file
                )

                posts = await self.vk_manager.get_vk_wall(
                    domain=binding.vk.domain,
                    page_size=binding.vk.post_count,
                    post_source=binding.vk.post_source,
                    last_post_id=last_post_id,
                )

                new_posts = sorted(posts, key=lambda p: p.date)

                if not new_posts:
                    log("✅ Новых постов нет.", indent=2)
                    continue

                if self.debug:
                    await save_new_posts_to_json(new_posts, NEW_POSTS_FILE)

                log(f"📬 Найдено {len(new_posts)} новых постов. Начинаю последовательную обработку...", indent=2)

                for post in new_posts:
                    if self._shutdown_event and self._shutdown_event.is_set():
                        log("⏹️  Остановка — прерываю обработку постов.", indent=3)
                        break

                    try:
                        log(f"⚙️ Обрабатываю пост {post.id}...", indent=3, padding_top=1)
                        prepared_post = await self.post_processor.process_post(post)

                        if prepared_post is None:
                            log("⚠️ Пост пропущен по условию.", indent=4)
                            await set_last_post_id(
                                binding_name,
                                binding.vk.domain,
                                post.id,
                                binding.vk.post_source,
                                settings.app.state_file,
                            )
                            continue

                        if not prepared_post.attachments and not prepared_post.text:
                            log("⚠️ Пост пустой после обработки, пропускаю.", indent=4)
                            await set_last_post_id(
                                binding_name,
                                binding.vk.domain,
                                post.id,
                                binding.vk.post_source,
                                settings.app.state_file,
                            )
                            continue

                        try:
                            if binding.boosty and self.boosty_manager:
                                log(
                                    f"🚀 Публикую пост {post.id} в Boosty блог {binding.boosty.blog_name}...",
                                    indent=3,
                                    padding_top=1,
                                )
                                await self.boosty_manager.create_post(binding.boosty, prepared_post)

                            if binding.telegram:
                                log(f"✈️ Публикую пост {post.id} в Telegram каналы...", indent=3, padding_top=1)
                                await self.telegram_manager.post_to_channels(binding.telegram, [prepared_post])

                        except Exception as e:
                            log(f"❌ Не удалось опубликовать пост {post.id}: {e}", indent=4)
                            break
                        finally:
                            await delete_files_async(prepared_post.attachments)

                        await set_last_post_id(
                            binding_name, binding.vk.domain, post.id, binding.vk.post_source, settings.app.state_file
                        )
                        log(f"✅ Пост {post.id} успешно обработан и опубликован.", indent=4)

                    except Exception as e:
                        log(
                            f"❌ Ошибка при обработке поста {post.id}: {e}. Перехожу к следующей привязке...",
                            indent=3,
                        )
                        break

                else:
                    log(f"✅ Все новые посты для привязки {binding.vk.domain} обработаны.", indent=2)

            except Exception as e:
                log(f"❌ Критическая ошибка при получении постов для привязки {binding.vk.domain}: {e}", indent=2)
                if isinstance(e, VKApiError) and e.code in VK_RATE_LIMIT_ERROR_CODES:
                    log(
                        "⛔ VK ограничил запросы — прерываю обработку оставшихся привязок до следующего цикла.",
                        indent=2,
                    )
                    break
