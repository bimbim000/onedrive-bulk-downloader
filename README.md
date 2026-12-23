# OneDrive Bulk Downloader

Download files from OneDrive to a local directory with resumable transfers,
automatic retries, and optional progress notifications through [ntfy](https://ntfy.sh).

The tool uses the Microsoft Graph Explorer browser session instead of requiring you to register your own Azure application. This can be useful for restricted accounts, such as university accounts, that cannot register Azure applications.
You must sign in with an account that is authorized to access the files and has consented to the required Graph permissions.

This project is not affiliated with or endorsed by Microsoft.

## Requirements

- Windows, macOS, or Linux
- Python 3.10 or later
- A Microsoft account with access to the OneDrive files
- Permission to grant `Files.Read.All` and `Sites.Read.All` in Graph Explorer

This project was developed primarily for macOS. Windows and Linux have not been tested, so compatibility on those platforms is not guaranteed.

On macOS, the program uses `caffeinate` to help keep the computer awake while it runs. Windows and Linux are not kept awake automatically. Playwright may require additional system dependencies on some Linux distributions; see the
[Playwright browser requirements](https://playwright.dev/python/docs/browsers#install-system-dependencies).

## Installation

```bash
git clone https://github.com/bimbim000/onedrive-bulk-downloader
cd onedrive-bulk-downloader
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
cp config.example.json config.json
```

Modify `config.json` before running the downloader.

## Grant Graph Explorer permissions

Complete this once for your Microsoft account:

1. Open [Microsoft Graph Explorer](https://developer.microsoft.com/en-us/graph/graph-explorer)
   and sign in by clicking the profile picture.
2. Select your profile picture, then choose **Consent to permissions**.
3. Select `Files.Read.All` and `Sites.Read.All`, then grant consent if your
   organization allows it.
4. Run a query, for example `GET https://graph.microsoft.com/v1.0/me`, so
   Graph Explorer requests a token with those permissions.

Most organisations have the Microsoft Graph Explorer app automatically aproved.

## Configuration

Copy `config.example.json` to `config.json` and set the values for your
account and machine. Together, the two example files cover all settings read
from the configuration file: `config.example.json` is for your own drive, and
`config.shared_example.json` shows the additional shared-drive settings.

| Setting | Required | Description |
| --- | --- | --- |
| `source.mode` | No | `own_drive` (default) or `shared_drive`. |
| `source.start_path` | No | Folder path relative to the drive root. Empty or omitted means the drive root. |
| `source.target_user` | For `shared_drive` | Drive owner's email address or user principal name (UPN). |
| `download_dir` | Yes | Local destination for downloaded files. |
| `manifest_path` | Yes | Progress manifest path. Keep it with the downloads to move and resume them on another device. |
| `ntfy_server` | Yes | ntfy server URL, such as `https://ntfy.sh`. |
| `ntfy_topic` | Yes | Topic used for notifications. Choose a unique, hard-to-guess topic. |
| `max_parallel_downloads` | No | Number of files downloaded concurrently; defaults to `3`. |
| `progress_notify_every_gb` | No | Download progress interval for ntfy notifications, in GB; defaults to `5`. |
| `log_file` | No | Log file path; defaults to `onedrive_bulk_downloader.log`. |
| `verbose_console` | No | `false` (default) shows normal console output. Set to `true` to include DEBUG-level console messages. |
| `graph_explorer_url` | No | Graph Explorer page opened for sign-in; defaults to the Microsoft Graph Explorer URL in the example. |

### Logging and debug output

The rotating log file always records DEBUG-level details, even when
`verbose_console` is `false`. That setting only controls how much detail is
printed in the terminal. Logs rotate at five files of 20 MB each. They can
contain local paths and OneDrive file names, so review them before sharing.

The `--config` command-line option selects a configuration file for either
script. `fix_dates.py` also accepts `--dry-run`, which shows timestamp changes
without applying them; these are command-line options, not JSON settings.

### Download your own OneDrive (examples)

Full OneDrive:
```json
"source": { "mode": "own_drive" }
```

Specific folder or path
```json
"source": { 
  "mode": "own_drive",
  "start_path": "My Super Large Folder/Another Large Folder"
}
```

### Download a folder shared with you (example)

See `config.shared_example.json` for a complete example. Use this only for folders that are actually shared with your account.

```json
"source": {
  "mode": "shared_drive",
  "target_user": "owner@example.com",
  "start_path": "Team/Shared Folder"
}
```

Omit `source` or set its mode to `own_drive` to download your own OneDrive.

## Start a download

```bash
python main.py
```

Run this from the activated environment on Windows, macOS, or Linux.

To use a different configuration file:

```bash
python main.py --config config.shared_example.json
```

A browser window opens on Graph Explorer. Sign in and complete any
multi-factor authentication prompts. The downloader continues when it can
read a valid token from the Graph Explorer page. On later runs, the saved
browser profile is reused from `~/.onedrive_downloader/browser_profile` to preserve existing sign-in sessions. The token is refreshed by reloading the page about every 45 minutes.

> [!IMPORTANT]
> By default, the file dates are not set to the ones in OneDrive. See [the section below](#restore-original-file-dates) on how to run it manually.

While running, the downloader:

- attempts to keep macOS awake with `caffeinate` (other platforms use their
  normal power settings)
- saves progress regularly so interrupted downloads can be resumed
- retries failed downloads and recovers from network interruptions
- sends ntfy notifications at startup, periodically during the download, and
  when it completes or encounters errors
- writes messages to the terminal and detailed, rotating logs to
  `onedrive_bulk_downloader.log` (up to five 20 MB log files)

## Stop safely

Press **Ctrl+C once** in the terminal to stop gracefully. The downloader stops starting new files, lets active chunks finish, saves progress, and exits. A partially downloaded file remains as `filename.partial` and is resumed the next time you run the program.

Avoid pressing **Ctrl+C repeatedly** or force-killing the process. Doing so may interrupt a write. The downloader checks the file size on the next run, but the affected file may need to be downloaded again.

To run it in the background on macOS or Linux:

```bash
nohup python3 main.py > /dev/null 2>&1 &
```

Stop it with `kill <PID>`. Find the process ID with `ps aux | grep '[m]ain.py'`.

For long-running downloads on any platform, connect the computer to power and adjust its sleep settings. On macOS, `caffeinate` does not override every system sleep or power setting.

## Resume on another device

1. Copy the download directory, including `.manifest.json`, to the other
   device.
2. Install Python and the project dependencies there.
3. Sign in to Graph Explorer and grant the required permissions on that device
   if you have not already done so.
4. Copy `config.example.json` to `config.json` and update `download_dir` and
   `manifest_path` to point to the copied files.
5. Run `python main.py`. Sign in again; the manifest lets the downloader skip
   files that are already complete.

The browser profile is stored locally on each device at
`~/.onedrive_downloader/browser_profile` and is not included with the downloads.
That existing directory name is retained so previous sign-in sessions continue to work.

## Restore original file dates

Regular HTTP downloads use the download time as the local modification time. Run `fix_dates.py` after downloading to restore the original OneDrive dates using the existing manifest:

```bash
python fix_dates.py
```

The script retrieves dates in Graph API batches of 20 files. It always sets the modification time. On macOS, it also sets the creation time when `SetFile` is available (included with Xcode Command Line Tools). On Windows and Linux, creation dates are skipped with a warning.

Options:

- `--dry-run`: report intended changes without modifying timestamps.
- `--config config.shared_example.json`: use a different configuration file.

## Privacy and limitations

- Access tokens are read from the Graph Explorer page and kept in memory; do
  not share your browser profile or logs. Microsoft may change the Graph
  Explorer interface, which could break the browser automation.
- The browser profile is stored locally under
  `~/.onedrive_downloader/browser_profile`.
- The `shared_drive` mode works only when the folder is genuinely shared with
  your account. It does not grant access beyond your existing permissions.
- ntfy topics on the public ntfy service are not private or access-controlled.
  Treat the topic name like a password and do not publish it. Notifications
  can include local paths and a OneDrive file path when a download fails, so
  use a private/self-hosted ntfy server if that information is sensitive.
- Very high download concurrency may look unusual to a service. The downloader
  uses retries and backoff, with a deliberately low default concurrency.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
