# Reposter

## Description

`Reposter` is an automated tool for synchronizing and reposting content between VK.ru, Telegram and Boosty social networks. The application periodically checks for new posts in specified VK sources, processes them (including downloading media files using yt-dlp), and publishes them to target Telegram channels or Boosty blogs. Flexible configuration of reposting rules and download parameters is supported.

## Features

* **Automated Monitoring:** Periodic checking for new posts in VK (from group walls or VK Donut).
* **Flexible Reposting Rules:** Configuration of bindings between VK sources and target Telegram channels or Boosty blogs.
* **Media Processing:** Downloading videos and audio from various platforms (via yt-dlp) and their subsequent publication.
* **Telegram Support:** Sending text messages, photos, videos, audio, and documents to Telegram channels.
* **Boosty Support:** Publishing posts with videos and text to Boosty blogs.
* **Session Management:** Using Pyrogram session files for Telegram to maintain authorization.
* **Configurable Parameters:** All key application parameters are set via the `config.yaml` file.

## Installation

You can also download a pre-built application from the [Releases](https://github.com/your-username/reposter/releases) section.

1. **Clone the repository:**

    ```bash
    git clone https://github.com/your-username/reposter.git
    cd reposter
    ```

2. **Create a virtual environment and install dependencies:**
    Use `uv` (recommended) or `pip`:

    **With uv:**

    ```bash
    uv venv
    source .venv/bin/activate # Linux/macOS
    .venv\Scripts\activate # Windows
    uv pip install -e .
    ```

    **With pip:**

    ```bash
    python -m venv .venv
    source .venv/bin/activate # Linux/macOS
    .venv\Scripts\activate # Windows
    pip install -e .
    ```

## Configuration

The main project configuration is located in the `config.yaml` file. Create this file in the project's root directory if it doesn't exist, and fill it with the following data. Some parameters can also be set via environment variables.

```sh
# Example .env
# --- Core tokens and keys (can also be set via environment variables) ---
TELEGRAM_API_ID: Your Telegram API ID
TELEGRAM_API_HASH: Your Telegram API Hash
```

```yaml
# Example config.yaml
# --- Application settings ---
app:
  wait_time_seconds: 600 # Interval between checking for new posts (in seconds). Minimum 1.
  state_file: state.yaml # File name for saving application state (e.g., IDs of last posts).
  session_name: user_session # Pyrogram session name for Telegram.
  binding_pause: # Random pause range between bindings, in seconds.
    min_seconds: 5
    max_seconds: 15
  flood_control: # Exponential backoff on VK rate limit / Flood control errors.
    max_attempts: 6
    initial_delay_seconds: 30
    max_delay_seconds: 300

# --- Reposting rules (list of VK -> Telegram/Boosty bindings) ---
bindings:
  - vk:
      domain: example_vk_group # Short name or ID of the VK group/user (e.g., "apiclub" or "1").
      post_count: 10 # Number of latest posts to check. Minimum 1.
      post_source: wall # Source of posts: "wall" (wall) or "donut" (VK Donut).
    telegram:
      channel_ids: # List of Telegram channel IDs or @usernames where posts will be sent.
        - -1001234567890 # Example channel ID (starts with -100)
        - "@my_telegram_channel" # Example @username channel
    boosty:
      blog_name: my_boosty_blog # Your Boosty blog name (the part after boosty.to/ in the URL)
  - vk:
      domain: example_vk_group # Short name or ID of the VK group/user (e.g., "apiclub" or "1").
      post_count: 10 # Number of latest posts to check. Minimum 1.
      post_source: wall # Source of posts: "wall" (wall) or "donut" (VK Donut).
    telegram:
      channel_ids: # List of Telegram channel IDs or @usernames where posts will be sent.
        - -1001234567890 # Example channel ID (starts with -100)
        - "@my_telegram_channel" # Example @username channel
  - vk:
      domain: example_vk_group # Short name or ID of the VK group/user (e.g., "apiclub" or "1").
      post_count: 10 # Number of latest posts to check. Minimum 1.
      post_source: wall # Source of posts: "wall" (wall) or "donut" (VK Donut).
    boosty:
      blog_name: my_boosty_blog # Your Boosty blog name (the part after boosty.to/ in the URL)
  # - Add other bindings here if needed

# --- Media downloader settings (yt-dlp) ---
downloader:
  # Cookie source for yt-dlp and the restart target, same string as
  # yt-dlp's --cookies-from-browser: browser[:profile[:keyring[:container]]]
  cookies_from_browser: "firefox:default-release-1"
  output_path: downloads # Path for temporary media file downloads.
  yt_dlp_opts: # Additional options for yt-dlp (see yt-dlp documentation).
    format: bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best
  retries:
    count: 3 # Number of file download attempts.
    delay_seconds: 10 # Delay between attempts (in seconds).
  browser_restart_wait_seconds: 30 # Wait time after browser restart.
  validate_downloads: false # Full ffmpeg integrity check of downloaded videos; re-download on failure.
```

The `browser` field is deprecated: when `cookies_from_browser` is not set it is used as before (without a profile). The Firefox profile accepts any form — the Firefox profile name (as in `-P`), the profile folder name, or a path; the app resolves it via `profiles.ini` itself. For Firefox only the given profile is restarted; for Chrome/Edge the whole browser is restarted.

`validate_downloads` (default `false`) runs a full ffmpeg decode of every downloaded video, cross-checks video/audio stream durations and decoded-vs-container duration, and treats truncated or corrupt files as failed download attempts — they are deleted and re-downloaded; if all attempts fail, the post is skipped and retried in the next cycle. Requires `ffmpeg`/`ffprobe` in PATH (skipped with a log warning when absent).

### Cookies over SSH (`cookies_via_ssh`)

When the app runs on a server without a browser, cookies can be fetched from a remote Windows machine over SSH. Requires key-based SSH auth, system `ssh`/`scp` on the app host, and an SSH server (Windows OpenSSH) on the remote machine with your key authorized:

```yaml
downloader:
  cookies_via_ssh:
    enabled: true
    host: "192.168.1.50"
    port: 22
    user: "vasya"
    # keyfile: "C:/Users/vasya/.ssh/id_ed25519" # omitted = default ssh key
    profile: "default-release-1" # Firefox profile name on the remote machine
    # firefox_path: "C:/Program Files/Mozilla Firefox/firefox.exe" # for cookie refresh
    # extra_ssh_args: ["-J", "jump@host"]
```

When enabled, this takes priority over `cookies_from_browser`: the app copies `profiles.ini` and `cookies.sqlite` (plus `-wal`/`-shm`) from the remote Firefox directory via `scp`, converts them into a Netscape cookies.txt and passes it to yt-dlp as `cookiefile`. Cookies are fetched lazily before the first download and refreshed on the "private video" trigger by opening a vk.com tab in the remote Firefox (`firefox_path` recommended; `-headless` is added automatically); the same `browser_restart_wait_seconds` pause applies before re-fetching. A failed fetch/refresh is logged and the app keeps running: public posts download without cookies, private ones fail their retries and are retried in the next cycle — posts are never permanently dropped. If the remote machine ends up logged out of VK, the fetch fails with an explicit log message when no cookies remain at all; a VK-only logout (other sites' cookies still present) shows up as persistent private-video failures instead, until someone logs into VK there again. `profile` and `firefox_path` values are interpolated verbatim into a double-quoted remote `cmd /c start` string — any realistic Windows path or profile name is safe (a `"` character is illegal in Windows filenames anyway). Each ssh/scp call has a 20 s total budget; if transfers routinely stall mid-way, pass `extra_ssh_args: ["-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2"]` — ssh then detects a dead connection itself after ~10 s, inside the budget, and its error lands in the log with the cause. The fetched cookies file (`reposter-ssh-cookies.txt` in the system temp directory) holds a live VK session — keep the app host's temp directory private to the user running reposter.

### Obtaining Tokens and Keys

#### Telegram (API ID and API Hash)

To interact with the Telegram API on behalf of a user, you will need `api_id` and `api_hash`.

1. Go to [my.telegram.org](https://my.telegram.org/).
2. Log in to your Telegram account.
3. Click "API development tools".
4. Fill in the fields:
    * **App title:** `Reposter` (or any other name)
    * **Short name:** `reposter`
    * **Platform:** `Desktop`
    * **URL:** (can be left empty)
    * **Description:** (can be left empty)
5. Click "Create app".
6. You will receive `App api_id` and `App api_hash`. Copy them and paste them into `config.yaml` in the corresponding `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` fields (or set them as environment variables).

The first time the application runs with this data, it will ask for your phone number and confirmation code to create a session file (whose name is specified in `app.session_name`), which will be used for subsequent authorization.

#### VK.ru (cookies)

VK requires a logged-in Firefox profile (permanent user tokens are not supported). `reposter` takes the cookies from the same source configured for the downloader:

* `downloader.cookies_from_browser: firefox:<profile>` — a local Firefox profile; `firefox` without a profile uses the default profile; only Firefox is supported for VK;
* `downloader.cookies_via_ssh` — when enabled, cookies are fetched from the remote Firefox over SSH and this source has priority over `cookies_from_browser`.

Log in to VK in that Firefox profile once. For every VK session `reposter` mints a short-lived web token from the cookies (`login.vk.ru/?act=web_token`) and calls VK methods through `web.api.vk.ru`. On an authorization error it retries once with a fresh token, and if the cookies are rejected it refreshes them (restarts the local Firefox or opens a VK tab in the remote Firefox over SSH) and retries once more. If VK still rejects the session after that, the call fails with `VKSessionExpiredError` and the binding is skipped without further retries; the next call (including the next binding) starts the recovery sequence again.

All requests to VK (`login.vk.ru` token mint and `web.api.vk.ru` methods) are sent at most once per second (`CALL_INTERVAL_SECONDS = 1.0` in `src/reposter/services/vk_web.py`). VK can still throttle requests with rate-limit errors (codes 6, 9 `Flood control`, 29). `reposter` retries both `utils.resolveScreenName` and `wall.get` with exponential backoff configured by `app.flood_control` (default: 30 s initial delay, doubled up to 300 s, 6 attempts total ≈ 12.5 min of waiting). If the flood-control retries are exhausted, the error is logged and the remaining bindings in the current cycle are skipped (the next cycle runs after `app.wait_time_seconds`). Between bindings `reposter` sleeps a random pause from `app.binding_pause` (default 5–15 s).

In `bindings[].vk.domain`, a positive numeric ID refers to a group and is sent as `-N` (for example `12345` → `owner_id` `-12345`); a negative number is used as `owner_id` as-is (`-12345` → `-12345`). A name (an optional leading `@` is stripped) is resolved via `utils.resolveScreenName` to a group or user owner ID. The health check verifies that a web token can be minted from the configured cookies.

#### Boosty (Authentication)

To work with the Boosty API, you will need to obtain authentication tokens:

1. **Obtain Tokens:**
    * You need to get `access_token`, `refresh_token`, and `device_id` from the Boosty API.
    * These tokens should be placed in the `auth.json` file in the project root directory.
    * The `auth.json` file should have the following structure:
      ```json
      {
        "access_token": "your_access_token_here",
        "refresh_token": "your_refresh_token_here",
        "device_id": "your_device_id_here",
        "expires_at": 0
      }
      ```

2. **Configure Blog Name:**
    * In your `config.yaml` file, specify the `blog_name` for each Boosty binding.
    * The `blog_name` is the part of the URL after `boosty.to/` in your blog's address.

## Running the Application

After configuring `config.yaml`, you can run the application:

```bash
uv run python -m src.reposter
```

or

```bash
uv run python main.py
```

To run in debug mode, use the `--debug` flag:

```bash
uv run python -m src.reposter --debug
```

## Development

### Running Tests

```bash
uv run pytest tests
```

### Linting Check (ruff)

```bash
uv run ruff check .
```

### Automatic Linting Fix (ruff)

```bash
uv run ruff check --fix .
```

### Formatting Check (ruff format)

```bash
uv run ruff format --check .
```

### Automatic Formatting Fix (ruff format)

```bash
uv run ruff format .
```

### Type Checking (pyright)

```bash
uv run pyright
```
