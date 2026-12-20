# type: ignore[reportPrivateUsage]
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from _pytest.monkeypatch import MonkeyPatch
from pydantic import ValidationError

from src.reposter.config.settings import (
    AppConfig,
    BindingConfig,
    BindingPauseConfig,
    BoostyConfig,
    CookiesViaSshConfig,
    DownloaderConfig,
    FloodControlConfig,
    RetryConfig,
    Settings,
    TelegramConfig,
    VKConfig,
)
from src.reposter.utils.browser import CookieSpec


class TestSettingsValidation:
    def test_telegram_config_empty_channel_ids(self):
        """Test validation error when telegram channel_ids is empty."""
        with pytest.raises(ValidationError) as exc_info:
            TelegramConfig(channel_ids=[])

        assert "Список channel_ids не может быть пустым" in str(exc_info.value)

    def test_telegram_config_invalid_channel_ids(self):
        """Test validation error when telegram channel_ids are invalid."""
        with pytest.raises(ValidationError) as exc_info:
            TelegramConfig(channel_ids=["invalid_channel"])

        assert "Некорректный формат channel_id" in str(exc_info.value)

    def test_binding_config_no_targets(self):
        """Test validation error when binding has no targets."""
        with pytest.raises(ValidationError) as exc_info:
            BindingConfig(vk=VKConfig(domain="test", post_count=5, post_source="wall"))

        assert "Должен быть указан хотя бы один таргет" in str(exc_info.value)

    def test_settings_empty_bindings(self, monkeypatch: MonkeyPatch):
        """Test validation error when settings have empty bindings."""
        # Mock environment variables
        monkeypatch.setenv("VK_TOKENIST_KEY", "test_token")
        monkeypatch.setenv("TELEGRAM_API_ID", "12345")
        monkeypatch.setenv("TELEGRAM_API_HASH", "test_hash")

        # Create a temporary empty YAML file to avoid loading the main config
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp_file:
            tmp_file.write("app: {wait_time_seconds: 300}\nbindings: {}\n")
            tmp_yaml_path = tmp_file.name

        try:
            # Mock the YAML config source to use our temporary file
            with patch("src.reposter.config.settings.Settings.YamlConfigSource") as mock_yaml_source:
                mock_yaml_source.return_value.return_value = {}

                with pytest.raises(ValidationError) as exc_info:
                    Settings(bindings={})  # type: ignore[call-arg]

                assert "Словарь bindings не может быть пустым" in str(exc_info.value)
        finally:
            # Clean up temporary file
            import os

            os.unlink(tmp_yaml_path)

    def test_vk_config_domain_min_length(self):
        """Test validation error when VK config domain has min length."""
        with pytest.raises(ValidationError):
            VKConfig(domain="", post_count=5, post_source="wall")

    def test_boosty_config_blog_name_min_length(self):
        """Test validation error when Boosty config blog_name has min length."""
        with pytest.raises(ValidationError):
            BoostyConfig(blog_name="")

    def test_boosty_config_subscription_level_ge(self):
        """Test validation error when subscription_level_id is less than 1."""
        with pytest.raises(ValidationError):
            BoostyConfig(blog_name="test", subscription_level_id=0)

    def test_retry_config_count_ge(self):
        """Test validation error when retry count is less than 0."""
        from src.reposter.config.settings import RetryConfig

        with pytest.raises(ValidationError):
            RetryConfig(count=-1)

    def test_retry_config_delay_ge(self):
        """Test validation error when retry delay is less than 0."""
        with pytest.raises(ValidationError):
            RetryConfig(delay_seconds=-1)

    def test_downloader_config_output_path_exists(self):
        """Test that downloader config creates output path if it doesn't exist."""
        with tempfile.TemporaryDirectory() as temp_dir:
            non_existent_path = Path(temp_dir) / "new_dir"
            config = DownloaderConfig(output_path=non_existent_path)
            # This should succeed and create the directory
            assert config.output_path.exists()

    def test_downloader_config_validate_downloads_default_false(self):
        """Validation is disabled by default (current behavior preserved)."""
        config = DownloaderConfig()
        assert config.validate_downloads is False

    def test_downloader_config_validate_downloads_explicit(self):
        """validate_downloads can be enabled explicitly."""
        config = DownloaderConfig(validate_downloads=True)
        assert config.validate_downloads is True

    def test_settings_valid_creation(self, monkeypatch: MonkeyPatch):
        """Test creating valid settings."""
        # Mock environment variables
        monkeypatch.setenv("VK_TOKENIST_KEY", "test_token")
        monkeypatch.setenv("TELEGRAM_API_ID", "12345")
        monkeypatch.setenv("TELEGRAM_API_HASH", "test_hash")

        # Mock the YAML config source to return empty dict (no file loading)
        with patch("src.reposter.config.settings.Settings.YamlConfigSource") as mock_yaml_source:
            mock_yaml_source.return_value.return_value = {}

            # Create settings directly without loading from YAML
            settings = Settings(
                bindings={
                    "test_binding": BindingConfig(
                        vk=VKConfig(domain="test", post_count=5, post_source="wall"),
                        telegram=TelegramConfig(channel_ids=["@test_channel"]),
                    )
                },
            )  # type: ignore[call-arg]

            # Check that the bindings were correctly set
            assert len(settings.bindings) == 1
            assert "test_binding" in settings.bindings

    def test_settings_tokenist_url_default(self, monkeypatch: MonkeyPatch):
        monkeypatch.setenv("VK_TOKENIST_KEY", "test_key")
        monkeypatch.setenv("TELEGRAM_API_ID", "12345")
        monkeypatch.setenv("TELEGRAM_API_HASH", "test_hash")

        with patch("src.reposter.config.settings.Settings.YamlConfigSource") as mock_yaml_source:
            mock_yaml_source.return_value.return_value = {}
            settings = Settings(
                bindings={
                    "b": BindingConfig(
                        vk=VKConfig(domain="d"),
                        telegram=TelegramConfig(channel_ids=["@c"]),
                    )
                },
            )  # type: ignore[call-arg]

        assert settings.vk_tokenist_key == "test_key"
        assert settings.vk_tokenist_url == "http://127.0.0.1:8765"

    def test_settings_tokenist_url_custom(self, monkeypatch: MonkeyPatch):
        monkeypatch.setenv("VK_TOKENIST_KEY", "test_key")
        monkeypatch.setenv("VK_TOKENIST_URL", "https://tokenist.example.ts.net")
        monkeypatch.setenv("TELEGRAM_API_ID", "12345")
        monkeypatch.setenv("TELEGRAM_API_HASH", "test_hash")

        with patch("src.reposter.config.settings.Settings.YamlConfigSource") as mock_yaml_source:
            mock_yaml_source.return_value.return_value = {}
            settings = Settings(
                bindings={
                    "b": BindingConfig(
                        vk=VKConfig(domain="d"),
                        telegram=TelegramConfig(channel_ids=["@c"]),
                    )
                },
            )  # type: ignore[call-arg]

        assert settings.vk_tokenist_url == "https://tokenist.example.ts.net"

    def test_settings_tokenist_key_required(self, monkeypatch: MonkeyPatch):
        monkeypatch.delenv("VK_TOKENIST_KEY", raising=False)
        monkeypatch.setenv("TELEGRAM_API_ID", "12345")
        monkeypatch.setenv("TELEGRAM_API_HASH", "test_hash")

        with patch("src.reposter.config.settings.Settings.YamlConfigSource") as mock_yaml_source:
            mock_yaml_source.return_value.return_value = {}
            with pytest.raises(ValidationError) as exc_info:
                Settings(
                    bindings={
                        "b": BindingConfig(
                            vk=VKConfig(domain="d"),
                            telegram=TelegramConfig(channel_ids=["@c"]),
                        )
                    },
                )  # type: ignore[call-arg]
            assert "VK_TOKENIST_KEY" in str(exc_info.value)

    def test_binding_config_with_telegram_only(self):
        """Test binding config with only telegram target."""
        binding = BindingConfig(
            vk=VKConfig(domain="test", post_count=5, post_source="wall"),
            telegram=TelegramConfig(channel_ids=["@test_channel"]),
        )
        assert binding.telegram is not None
        assert binding.boosty is None

    def test_binding_config_with_boosty_only(self):
        """Test binding config with only boosty target."""
        binding = BindingConfig(
            vk=VKConfig(domain="test", post_count=5, post_source="wall"), boosty=BoostyConfig(blog_name="test_blog")
        )
        assert binding.boosty is not None
        assert binding.telegram is None

    def test_binding_config_with_both_targets(self):
        """Test binding config with both telegram and boosty targets."""
        binding = BindingConfig(
            vk=VKConfig(domain="test", post_count=5, post_source="wall"),
            telegram=TelegramConfig(channel_ids=["@test_channel"]),
            boosty=BoostyConfig(blog_name="test_blog"),
        )
        assert binding.telegram is not None
        assert binding.boosty is not None


class TestYamlConfigSource:
    @pytest.fixture
    def mock_settings_cls(self):
        """Fixture for a mock settings class."""
        return type("MockSettings", (Settings,), {})

    def test_file_changed_os_error(self, mock_settings_cls: type[Settings], tmp_path: Path):
        """Test that _file_changed returns False on OSError."""
        # Arrange
        yaml_path = tmp_path / "config.yaml"
        source = Settings.YamlConfigSource(mock_settings_cls, yaml_path)
        with patch("pathlib.Path.stat", side_effect=OSError):
            # Act & Assert
            assert not source._file_changed()

    def test_read_yaml_not_a_dict(self, mock_settings_cls: type[Settings], tmp_path: Path):
        """Test that _read_yaml returns an empty dict if YAML is not a dict."""
        # Arrange
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("not a dict")
        source = Settings.YamlConfigSource(mock_settings_cls, yaml_path)
        # Act
        data = source._read_yaml()
        # Assert
        assert data == {}

    def test_read_yaml_exception(self, mock_settings_cls: type[Settings], tmp_path: Path):
        """Test that _read_yaml returns an empty dict on exception."""
        # Arrange
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("invalid: yaml: here")
        source = Settings.YamlConfigSource(mock_settings_cls, yaml_path)
        # Act
        data = source._read_yaml()
        # Assert
        assert data == {}

    def test_get_field_value_not_in_data(self, mock_settings_cls: type[Settings], tmp_path: Path):
        """Test get_field_value when the field is not in the data."""
        # Arrange
        yaml_path = tmp_path / "config.yaml"
        source = Settings.YamlConfigSource(mock_settings_cls, yaml_path)
        with patch.object(source, "_read_yaml", return_value={}):
            # Act
            value, _, is_complex = source.get_field_value(None, "some_field")
            # Assert
            assert value is None
            assert not is_complex

    def test_file_not_changed(self, mock_settings_cls: type[Settings], tmp_path: Path):
        """Test that the YAML file is not re-read if it hasn't changed."""
        # Arrange
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("app: {wait_time_seconds: 120}")
        source = Settings.YamlConfigSource(mock_settings_cls, yaml_path)

        # Act
        first_read = source._read_yaml()
        second_read = source._read_yaml()

        # Assert
        assert first_read is second_read


class TestAppPacingConfig:
    def test_defaults(self):
        app = AppConfig()
        assert app.binding_pause.min_seconds == 5.0
        assert app.binding_pause.max_seconds == 15.0
        assert app.flood_control.max_attempts == 6
        assert app.flood_control.initial_delay_seconds == 30.0
        assert app.flood_control.max_delay_seconds == 300.0

    def test_binding_pause_rejects_max_less_than_min(self):
        with pytest.raises(ValidationError):
            BindingPauseConfig(min_seconds=10, max_seconds=5)

    def test_flood_control_rejects_max_delay_less_than_initial(self):
        with pytest.raises(ValidationError):
            FloodControlConfig(initial_delay_seconds=30, max_delay_seconds=10)

    def test_flood_control_rejects_zero_attempts(self):
        with pytest.raises(ValidationError):
            FloodControlConfig(max_attempts=0)

    def test_flood_control_rejects_negative_delays(self):
        with pytest.raises(ValidationError):
            FloodControlConfig(initial_delay_seconds=-1)


class TestDownloaderCookiesSpec:
    def test_cookie_spec_parses_spec_field(self):
        config = DownloaderConfig(cookies_from_browser="firefox:default-release-1")
        assert config.cookie_spec == CookieSpec(browser="firefox", profile="default-release-1")

    def test_cookie_spec_falls_back_to_legacy_browser(self):
        config = DownloaderConfig(browser="edge")
        assert config.cookie_spec == CookieSpec(browser="edge")

    def test_spec_wins_over_legacy_browser(self):
        config = DownloaderConfig(browser="chrome", cookies_from_browser="firefox:default-release-1")
        assert config.cookie_spec == CookieSpec(browser="firefox", profile="default-release-1")

    def test_unknown_browser_rejected(self):
        with pytest.raises(ValidationError):
            DownloaderConfig(cookies_from_browser="lynx:default")

    def test_empty_spec_rejected(self):
        with pytest.raises(ValidationError):
            DownloaderConfig(cookies_from_browser="   ")


class TestCookiesViaSsh:
    def test_default_disabled(self):
        config = DownloaderConfig()
        assert config.cookies_via_ssh.enabled is False

    def test_disabled_partial_config_allowed(self):
        cfg = CookiesViaSshConfig()
        assert cfg.enabled is False
        assert cfg.port == 22
        assert cfg.extra_ssh_args == []

    def test_enabled_requires_connection_fields(self):
        with pytest.raises(ValidationError):
            CookiesViaSshConfig(enabled=True, host="10.0.0.5", user="vasya")  # profile missing
        with pytest.raises(ValidationError):
            CookiesViaSshConfig(enabled=True, user="vasya", profile="dev")  # host missing
        with pytest.raises(ValidationError):
            CookiesViaSshConfig(enabled=True, host="10.0.0.5", profile="dev")  # user missing

    def test_enabled_rejects_out_of_range_port(self):
        with pytest.raises(ValidationError):
            CookiesViaSshConfig(enabled=True, host="h", user="u", profile="p", port=0)
        with pytest.raises(ValidationError):
            CookiesViaSshConfig(enabled=True, host="h", user="u", profile="p", port=65536)

    def test_enabled_full_config_parses(self):
        cfg = CookiesViaSshConfig(
            enabled=True,
            host="10.0.0.5",
            port=2222,
            user="vasya",
            profile="dev",
            keyfile="C:/keys/id_ed25519",
            firefox_path="C:/Program Files/Mozilla Firefox/firefox.exe",
            extra_ssh_args=["-J", "jump@host"],
        )
        assert cfg.port == 2222
        assert cfg.extra_ssh_args == ["-J", "jump@host"]

    def test_settings_yaml_passthrough(self, monkeypatch: MonkeyPatch):
        monkeypatch.setenv("VK_TOKENIST_KEY", "test_token")
        monkeypatch.setenv("TELEGRAM_API_ID", "12345")
        monkeypatch.setenv("TELEGRAM_API_HASH", "test_hash")
        with patch("src.reposter.config.settings.Settings.YamlConfigSource") as mock_yaml_source:
            mock_yaml_source.return_value.return_value = {}
            settings = Settings(
                bindings={
                    "b": BindingConfig(
                        vk=VKConfig(domain="d"),
                        telegram=TelegramConfig(channel_ids=["@c"]),
                    )
                },
                downloader={"cookies_via_ssh": {"enabled": True, "host": "h", "user": "u", "profile": "p"}},
            )  # type: ignore[call-arg]
        assert settings.downloader.cookies_via_ssh.enabled is True
        assert settings.downloader.cookies_via_ssh.host == "h"
