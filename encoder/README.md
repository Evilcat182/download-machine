# DM Encoder

The desktop worker of [Download Machine](https://github.com/Evilcat182/download-machine). It encodes Download Machine's movies and series to H265 with your graphics card and sends them back. Download Machine then sorts them into the library.

The worker connects to Download Machine, not the other way around. You don't need to open a port, and it works with a changing IP. Download Machine sees the desktop as online while the worker is running.

## Set up

1. Open Download Machine → **Settings → Encoding**. Copy the **token**.
2. Start the worker:
   - **Windows:** unzip `DM-Encoder-windows.zip` and start `DM-Encoder.exe`. It runs in the tray.
   - **Linux:** unpack `dm-encoder-linux-x64.tar.gz` and run `./dm-encoder` in a terminal.
3. On first start the worker asks for:
   - the address of Download Machine, e.g. `http://192.168.10.80`;
   - the token;
   - a name for this computer.
4. The computer now shows up in **Settings → Encoding** as online.
5. Switch on **Encode before organizing** in the dashboard (Downloads).

### Start automatically

- **Windows:** tray icon → **Start with Windows**.
- **Linux:** run `./dm-encoder --autostart on`. This sets up a systemd user service that runs while you're logged in. Its log: `journalctl --user -u dm-encoder`.

### Other options

- `--setup`: enter the address and token again.
- `--test`: check ffmpeg, the graphics card and the connection.
- `--encoder hevc_nvenc`: use a specific encoder instead of detecting one. The choices are `hevc_nvenc`, `hevc_qsv`, `hevc_amf`, `hevc_vaapi` and `libx265`.
- `--no-tray`: run without the tray icon and log to the console.

The settings are kept in:
- **Windows:** `%APPDATA%\DM-Encoder\config.json`
- **Linux:** `~/.config/dm-encoder/config.json`

The log `dm-encoder.log` is in the same folder.

## What it does

1. **Wait for work:** it asks Download Machine for a job and waits for an answer (a long poll). A job starts within a second of a download finishing.
2. **Download:** it copies the video to a temporary folder. An interrupted download picks up where it stopped.
3. **Encode:** it uses ffmpeg with the first encoder that works on this computer:
   - **encoder:** NVIDIA NVENC, Intel Quick Sync, AMD AMF, VAAPI (Linux), or the CPU (x265) as a fallback;
   - **size:** scaled down to the height set in Download Machine, never scaled up;
   - **other streams:** audio, subtitles and chapters are copied unchanged.
4. **Upload:** it sends the result back in parts, which also picks up after an interruption. Then it deletes its temporary files.
5. **Check:** Download Machine checks the result and keeps the original if the result is broken or not smaller.

**Pause** (tray menu, or in Download Machine's settings) pauses the running encode and takes no new jobs.

If the computer shuts down mid-job, Download Machine gives the job out again. It starts over when the worker is back.

## Running from source

The worker only needs Python 3.10+ and ffmpeg:

```
python3 dm_encoder.py
```

It looks for ffmpeg next to the script, then on the PATH. The tray icon needs `pip install pystray pillow`.
