# funscript-gen

[繁體中文](README.zh.md) | **English**

Analyses the motion between the people in a video and generates a `.funscript` script automatically.

It works as "the AI understands the picture, the computer measures the motion":
- A **vision-language model** (a vLLM or Ollama server you run yourself, Qwen3-VL-8B by default) decides which region of the picture each scene should look at, and whether anyone is in the picture.
- **Local computer vision** (optical flow) measures the displacement of the motion frame by frame, decides the high/low direction and writes the funscript.

It is currently tuned and validated for **anime** videos. This document describes the features, installation, usage and current limitations; to take part in development see [DEVELOPMENT.md](DEVELOPMENT.md) (in Traditional Chinese).

The documents and the interface use neutral terms for the tracked parts: the “active part” is the main object that moves back and forth in the picture, the “counterpart” is what it makes contact with, and the “target part / target region” is where the motion is measured.

The interface (CLI messages, web UI, desktop app) comes in Traditional Chinese and English, and any other language can be added as a language pack; see [Language](#language).

---

## Features

### Analysis

| Feature | Description |
|---|---|
| Scene splitting | Detects scene cuts and analyses each scene on its own; scenes longer than 20 s are split again |
| AI scene analysis | Calls a vision-language model (any OpenAI-compatible API, or Ollama) to decide the region to analyse in each scene; identical requests are cached, so running again does not wait for the AI |
| Candidate region check | On by default: several candidate regions are cropped into small images and the AI picks once more; the pick replaces the original region only if its motion is not weaker. One more AI call per scene |
| Hold at the top in scenes with nobody | On by default: intros, endings, black frames and other scenes with nobody in them output no motion and hold at the top of the output range |
| Stroke range check | On by default: the AI judges whether the tip and the whole of the active part can be seen; when the tip is not seen the scene's strokes are clipped to 80 (`--range-cap`). One more AI call per scene; the current models almost always answer "not seen" (see "Known issues") |
| Optical flow (default) | Finds the main back-and-forth motion inside the analysis region and subtracts the camera's own movement; needs no skeleton recognition, so it works on close-ups, first-person views, occluded views and animation |
| Hybrid (experimental) | `--focus hybrid`: also asks the AI to box the target region, and looks at that region when it is clearly visible. About twice the AI time |
| Skeleton mode | `--mode pose`: recognises both people's skeletons and measures distances between body parts; needs both people fully in frame, which anime almost never has. Needs a separate install (`./set-env.sh --pose`) |

### High/low direction

The motion in the picture first has to be assigned "which way is the push in". The default is "moving up = a higher position", but front-view and first-person shots are often upside down for a whole video, so there are these corrections:

| Feature | Description |
|---|---|
| Same direction across the chunks of a long shot | On by default: the 20 s chunks of one long shot use a consistent direction |
| Direction from the part boxes | On by default (`--no-part-sign` turns it off): a detection model made for anime finds the active part and the counterpart; apart = pulled back = high, and scenes that move against that are flipped automatically. Only works for scenes where both can be seen; the first use downloads a model of about 43 MB; on the CPU it adds about half to the processing time (a GPU can be used, see "Installation") |
| Direction from stroke speed | On by default (`--no-asym-sign` turns it off): the push in is usually fast and the pull back slow, so scenes that clearly rise faster than they fall are flipped automatically; the timing of impact sounds is also taken into account |
| Hints for possibly upside-down scenes | The summary and the scene table list scenes that may be upside down but were not flipped automatically; the Edit tab's player shades them, and "Next to check" goes through them one by one. The scene table's "Direction confidence" column is high, medium or low by the evidence; "low" means no evidence for the direction at all (about half of such scenes were upside down in validation, and they are about a quarter of all scenes), and those are shaded too, so check them first |
| Manual flip | Flip the whole script with `--invert`; flip a single scene with "Flip this scene" (or `V`) in the web UI's Edit tab, or `--flip-scenes 0,3` on the CLI |

### Output

| Feature | Description |
|---|---|
| Rhythm filter | On by default: when the motion has a clear rhythm, drift and unrelated wobble are filtered out |
| Stroke size mode | Keep the size (default): the big motions of the whole video are full strokes and small motions give short strokes; fill the range: every stroke is full length |
| Shrinking at high frequency | Above 2 strokes per second the strokes get gradually shorter, and from 3 per second they shrink to 50% so the device can keep up (`--freq-limit 0` turns it off) |
| Rests and extra points | Off by default: keep the rests (`--dwell`), add points on slow long strokes (`--curve`), hold the position during pauses (`--hold`) |
| Bridging scene cuts | On by default: when the next scene does not continue the previous scene's rhythm at a cut, one repeat of the previous scene's motion is added so the cut does not stall or jerk (`--no-bridge` turns it off) |
| Keep the height of slow motion (experimental) | `--scene-center`: in scenes without a clear rhythm, slow large strokes also keep their height |
| Output settings | Output range (e.g. 40–90), stroke multiplier, maximum speed, minimum stroke size |
| Pitch, surge, twist and roll axes (experimental) | Off by default; experimental: `--pitch` (R2), `--surge` (L1), `--twist` (R0) and `--roll` (R1) also write `<name>.pitch.funscript`, `<name>.surge.funscript`, `<name>.twist.funscript` and `<name>.roll.funscript` (`--axes-merged` puts them into the same file). The web UI always offers both downloads: one file per axis, and, in a separate box, one file with all axes (it downloads under the main file's name, `<name>.funscript`). Pitch and surge are smaller copies of the stroke (position = 50 − gain × stroke; `--axes-follow same` for the same direction); twist appears only where several strokes in a row are small, twisting back and forth once per stroke (one side at the stroke's low point, the other at its high point), and stays at 50 elsewhere. Pitch, surge and twist are derived from the stroke (a run of points that do not move keeps only its two ends, so the twist file is small), not measured from the picture; sway is not generated. Hand-made multi-axis scripts mostly do this, but the way differs by author, so it does not make the stroke more accurate, and an axis is only as right as the stroke's direction and size. Roll is the one axis that looks at the picture: it follows how the active part rotates in it. Each scene's axis when the part first shows (the angle comes from the line between the two parts in the part detection, or from the direction of the optical flow inside the part box, whichever measures more of the scene; an angle is measured only where the active part stays in sight and the stroke direction is clear; the first stretch where the part is in sight when it is not there at the start of the scene) is 0 degrees; after that the roll moves `--roll-gain` points per degree that the active part's axis has turned from it (positive: the top turns to the right of the picture; every scene starts at 50; a rotation under 5 degrees and the time where no angle is measured go back to 50, the last value holding for 3 seconds before it eases back; the level moves between scenes over 1 s). Check it in the scene table's Initial axis and rotation column and the lines in the preview (white dashed: the initial axis; yellow: the axis as measured now, with the degrees it has turned); it has not been compared with hand-made scripts (too few samples; the feature was finished first), and the sign is unverified |

### Other

| Feature | Description |
|---|---|
| Web UI | Upload a video, adjust the settings, download the script, see the signal plot and the scene table; remembers the last settings, can cancel while running; the AI connection is set on the page; manages the files made before |
| Batch | Process several videos at once (the web UI's Batch tab, CLI `batch`); when one fails the next one continues; the CLI skips videos that already have a script, so running it again after an interruption carries on |
| Preview and edit player | Like OpenFunscripter: position bar, an action timeline that scrolls with playback (the reference script can be overlaid), a speed heat map, keyboard control, slower/faster playback; draws the region analysed in each scene over the video; the Generate tab's player only previews; the Edit tab's player has draggable splitters for the video/timeline height and the side panel width (double-click resets), and can flip a scene, enlarge or shrink one scene's strokes, set a scene's tops or bottoms to given positions, and edit actions directly; every axis of a multi-axis script (one file per axis, or one file with several axes) gets its own strip under the timeline |
| Multi-axis script tool | The Tools tab: merges the files of the axes into one file, or splits a file with several axes into one file per axis, recognized automatically and shown first; the desktop app can fill in the axis files of the same folder, write directly (keeping a `.backup` or overwriting the original) or save elsewhere |
| Presets | `--preset` and the web UI's "Preset": `default` is the default values, `user` is the author's web UI settings (Hybrid, keep rests, add points on long strokes); its output follows hand-made scripts more closely on scenes whose direction is right, and its F1 is close to the default, but its correlation with hand-made scripts is slightly lower |
| Fast recompute | When only the output settings change for the same video, the last analysis is reused and the web UI finishes in about a second; on the CLI save the analysis with `generate --save-analysis` and recompute with other settings using `render` |
| Records how it was made | The output file records the program version, the AI model and all settings, so it can be reproduced |
| Comparison with hand-made scripts | With a reference script, `compare` or the web UI's reference script computes how well the turning points match (F1) and the correlation |
| Languages | Traditional Chinese and English; further languages are added as language packs (see [Language](#language)) |

The CLI and the web UI have exactly the same settings.

### Accuracy

On 78 anime videos that come with hand-made scripts, the turning-point match (F1, 1 = identical) varies a lot with the material: about 0.8 for the sources used while tuning the program, and about 0.67 on average for the 47 new sources that were never used. Short single-scene videos are almost the same as the hand-made script (0.90–0.99); long multi-scene videos are worse, mainly because the high/low direction is judged wrongly and because scenes without a clear rhythm miss many strokes (see "Known issues"). For the detailed numbers see [DEVELOPMENT.md](DEVELOPMENT.md#目前的驗證結果).

---

## Installation

### Windows portable build

Download `FunscriptGen-<version>-win64.zip` from the [GitHub Releases page](https://github.com/yumeyis/funscript-gen/releases/latest) and extract it anywhere that can be written to (for example the desktop or `D:\`, not `C:\Program Files`); there is no need to install Python. Requires Windows 10 / 11, 64-bit.

- **Graphical interface**: double-click `FunscriptGen.exe`; it opens in a window of its own (using the system's WebView2; when that is missing it opens the default browser). It is used like the [web UI](#web-ui) below, but there is no upload: the Generate, Batch, Edit and Tools tabs read the files on the computer directly, by dropping them on the box, pressing "Choose…" or pasting the path. Closing the window ends the program.
- **Command line**: run `funscript-gen.exe` in the folder; the arguments are the same as the [CLI](#cli) below (replace `uv run funscript-gen` with `funscript-gen.exe`).
- Settings, caches and the graphical interface's output are all kept in `data\` in the folder and nothing is written to the user's folders; deleting the folder uninstalls it, and when updating, copy the old version's `data\` into the new one to keep the settings.
- The folder `lang\` beside the exe holds the language packs; see [Language](#language).
- With a graphics card, optical flow and part detection use the GPU automatically (OpenCL and DirectML). The skeleton mode is not included.
- The program is not digitally signed, so on the first run Windows may show "Windows protected your PC"; press "More info" → "Run anyway".

### Install from source

Requires Linux. Run `set-env.sh` once to finish the installation (it can be run again; finished steps are skipped):

```bash
./set-env.sh          # interactive: asks whether to install uv when it is missing, and asks for the AI API connection
./set-env.sh -y       # non-interactive: installs uv automatically, and only creates .env from the template when it is missing
./set-env.sh --test   # runs the unit tests after installing
./set-env.sh --pose   # also installs the PyTorch and YOLO the skeleton mode needs (about 0.8 GB)
```

It goes through: checking [uv](https://docs.astral.sh/uv/) (it can be installed automatically) → installing Python 3.12 and the pinned packages → creating `.env` → testing the AI API connection. It can also be installed by hand with `uv sync`.

> **With Docker**: when you do not want to install Python on the host, build an image from the files in [docker/](docker/README.md); `docker compose up -d --build` starts the web UI, and there is also a version that starts Ollama (Qwen3-VL) along with it (needs an NVIDIA graphics card). Inside the container optical flow and part detection run on the CPU only; see [docker/README.md](docker/README.md).

> **The skeleton mode** is optional (`uv sync --extra pose`, CPU PyTorch); once it is installed, `uv sync` also needs `--extra pose`, otherwise it is removed (`uv run` does not remove it). To run skeleton detection on an NVIDIA GPU, install `uv sync --extra pose-cuda` instead (the CUDA build of PyTorch, about 2.5 GB; use one of the two and keep it in every later `uv sync`; `./set-env.sh --pose-cuda` does the same). The first use downloads a model of about 6 MB.

> **GPU acceleration**: three steps can use the GPU, optical flow, part detection and skeletons. The default is Auto (a GPU when one is usable, otherwise the CPU); in the web UI's Settings tab under "Compute device" or with the CLI's `--compute`, `--flow-compute` etc. it can be set to always use the GPU or the CPU. Optical flow uses the OpenCL built into the graphics driver, so nothing needs installing; the numbers computed on a GPU differ very slightly from the CPU's, so the same video can give slightly different scripts on a computer with and without a GPU; choose CPU for exactly the same result as the CPU's. The CLI prints the device actually used (`optical flow ran on …`, `part check ran on …`) and the web UI writes it in the result as "Compute device".

> **GPU acceleration for the part check**: on Windows the DirectML build is installed automatically (any GPU); on Linux the CPU build is installed by default; replace the non-Windows `onnxruntime` in `pyproject.toml` with `onnxruntime-gpu[cuda,cudnn]` (NVIDIA, another download of about 1 GB of CUDA libraries) and run `uv sync` again, and the program uses it automatically (about 4 times faster, the same result as the CPU); the CLI prints the device actually used (`part check ran on …`).

### Setting up the AI backend

vLLM is recommended (fast, and handles several requests at once); with only one graphics card, or for a simple installation, use [Ollama](#with-ollama).

**The AI is optional**: when you would rather not set one up, turn off "Use the AI" in the web UI or add `--no-ai`; the whole picture is then the analysis region and the rest of the pipeline is the same. On the clips the author tuned the program on, the accuracy without the AI is clearly lower; on new sources that were not used for tuning, the measured difference was not clear (see the validation results in DEVELOPMENT.md). To try the program first, you can start without the AI.

#### With vLLM

Start vLLM on another host with a GPU (version 0.11 or later; the options below are for two 16 GB graphics cards):

```bash
vllm serve Qwen/Qwen3-VL-8B-Instruct \
  --tensor-parallel-size 2 \
  --max-model-len 16384 \
  --gpu-memory-utilization 0.90 \
  --limit-mm-per-prompt '{"image": 8, "video": 0}' \
  --api-key <your own key> \
  --host 0.0.0.0 --port 8000
```

Then copy `.env.example` to `.env` and fill in the connection details. They can also be entered directly in the web UI's Settings tab; "Save settings" writes them to `.env`:

```ini
VLLM_BASE_URL=http://<host>:8000/v1
VLLM_API_KEY=<your own key>
VLLM_MODEL=Qwen/Qwen3-VL-8B-Instruct
# VLLM_BBOX_FORMAT=rel1000   # optional: rel1000 (Qwen3-VL etc.) or abs (Qwen2.5-VL); empty = decided by the model's name
# VLLM_CONCURRENCY=8         # optional: requests sent at once (default 8; vLLM batches them, 16 is about twice as fast again)
```

Other OpenAI-compatible endpoints also work, for example LM Studio and llama.cpp's `llama-server`, but only vLLM and Ollama have been tested. Qwen3-VL-8B is recommended; Qwen3-VL-30B-A3B did worse in tests. External commercial APIs (OpenAI, Gemini, etc.) mostly refuse to analyse adult images, and they need the pictures uploaded to a third party, so a model you run yourself is recommended.

#### With Ollama

Needs an Ollama that supports Qwen3-VL (0.40.13 was tested). Download the model on the host with the GPU; Ollama accepts only local connections by default, so to use it from another computer set the environment variable `OLLAMA_HOST=0.0.0.0` before starting it:

```bash
ollama pull qwen3-vl:8b-instruct
```

`.env` (or choose "Ollama" for "Backend" in the web UI's Settings tab):

```ini
VLLM_BACKEND=ollama
VLLM_BASE_URL=http://<host>:11434
VLLM_MODEL=qwen3-vl:8b-instruct
# VLLM_NUM_CTX=16384         # optional: the context length of each request
```

- **One-click run**: after choosing "Ollama" for "Backend" in the web UI's Settings tab, a "one-click run" section appears: choose Docker (a container is created for you) or the installed Ollama, choose the model, and "Run and configure" starts Ollama, downloads the model and saves the endpoint and model into the settings (the saved API key is kept). The Ollama it started is stopped when the program ends. "Check status" shows what is running; "Remove the auto-installed Ollama" deletes the Docker container, model volume and image (an installed Ollama is not affected). The GPU in Docker mode needs the NVIDIA Container Toolkit; without it a CPU-only container is used (very slow). This has not been tested in every environment.
- Use the "Ollama" backend, and do not treat Ollama's `/v1` as an OpenAI-compatible endpoint: `/v1` uses Ollama's default context length, so sending 4 images at once is refused, and the description text before the images goes out of place.
- Graphics memory: the 8B model takes about 5.9 GB, and with the context about 8.5 GB of memory is needed. When it does not fit, Ollama puts part of it on the CPU and a request takes minutes; on an 8 GB graphics card use `qwen3-vl:4b-instruct` instead (about 3.2 GB, less accurate).
- Ollama handles only one request at a time (the server's `OLLAMA_NUM_PARALLEL` can be raised, but each one needs memory for a context), so the AI analysis is slower than with vLLM.

---

## Usage

### Web UI

```bash
./start-webui.sh                           # local only by default: http://127.0.0.1:7860
WEBUI_PORT=7861 ./start-webui.sh           # override a setting temporarily with an environment variable
```

The server settings are in the "settings" block at the top of `start-webui.sh`:

| Setting | Default | Description |
|---|---|---|
| `WEBUI_HOST` | `127.0.0.1` | Address to listen on; `0.0.0.0` lets other computers on the LAN connect |
| `WEBUI_PORT` | `7860` | Port |
| `WEBUI_OUTPUT_DIR` | `out/webui` | Where the generated funscripts are kept |

- Order of precedence: environment variable > `start-webui.local.sh` > the default in the script. Settings that belong to this computer only can go in `start-webui.local.sh` (listed in `.gitignore`), for example `WEBUI_HOST=0.0.0.0`.
- The web UI is designed for **one user and has no login**. When it is opened to the LAN (not `127.0.0.1`) the script shows a warning: anyone who can reach this computer can use it, and can change the AI endpoint and key.
- When the port is taken the script says which program holds it. The AI API settings go in `.env` or the web UI's Settings tab.
- It can also be run directly: `uv run funscript-gen webui --host … --port … --output-dir …`.
- **Desktop mode**: `uv run funscript-gen app` opens on this computer only (it picks a free port by itself; `--ui browser` uses the browser instead), reads the files on the computer directly instead of uploads (drop them on the box, press "Choose…" or paste the path), and can save the script beside the video (see step 2 below). A window of its own needs the optional package `uv sync --extra gui` (pywebview); without it the browser opens. The Windows portable build's `FunscriptGen.exe` is this mode.

Steps:

1. On first use, check the AI API in the Settings tab (the AI API, Compute device and Output files sections of the Settings tab can be collapsed): enter the endpoint URL and key, press "Get model list" to choose the model, then "Save settings".
2. Upload a video in the Generate tab. Desktop mode (`funscript-gen app`, the Windows build's `FunscriptGen.exe`) has no upload: drop the video on the "Video" box, press "Choose…" or paste the path, and the original file is read directly; the Batch tab likewise takes several videos or folders dropped on it (they are added to the list). For videos in desktop mode, tick "Also save the script beside the video" under "Output files" in the Settings tab and the script is saved as a `.funscript` with the video's name (a copy stays in the output folder; a script of the same name beside the video that funscript-gen did not make is never overwritten).
3. Adjust the settings. First choose one under "Preset" and press "Apply"; each can still be adjusted afterwards. The settings are in collapsible sections: "AI analysis", "Motion detection" and "Output range & amplitude" are open, while the less often changed "Direction", "Rhythm & frequency", "Stroke shape", "Multi-axis (experimental)" and "Advanced" start collapsed; click a title to open it. Leave the items marked "AI decides" empty. To score against a hand-made script, turn on "Use a reference script" under "Advanced", and an upload box appears (in desktop mode a path box, used like the video's). Whether the GPU or the CPU computes is set under "Compute device (GPU / CPU)" in the Settings tab (Auto / GPU / CPU, for everything or per step, Auto by default; changes are remembered at once, and neither the presets nor "Restore default settings" touch them).
4. Press "Generate funscript" below the video and the preset (it stays at the top of the screen while you scroll through the settings; "Cancel" next to it stops a run in progress). When it finishes, the preview, the download files, the signal plot and the scene analysis table appear on the right. Pressing Generate again for the same video after changing only the output settings reuses the last analysis and takes about a second; the video is analysed again only when an analysis setting (the AI, the analysis target, the optical flow width, the frame rate, the scene cut sensitivity, part boxes, etc.) or the AI endpoint changes. The Generate tab's settings are remembered when you press it (kept in `.webui-last.json`) and applied when the page is opened again; "Restore default settings" goes back to the defaults.
5. The **preview player** on the right loads the video and the script just made, to check while playing; with a reference script it is overlaid as a grey line. "Scene" in the info bar is the number of the scene at the current playback position (the same as `#` in the scene table). The box on the video is the region in which this scene's motion was analysed (tick "Analysis region" or press `R` to show or hide it): the solid one is the region in use, and the hybrid mode's other region is dashed; the info bar says which one is in use, and without a box it is the whole picture. It only previews here; to flip scenes or edit actions press "Edit" above the result, which opens this result in the Edit tab. When the output does not match the picture, first look at whether the box is where the motion is.
6. **When it is upside down**: press "Edit" in the Generate tab to open the result (or "Open in the Edit tab" in the Batch tab), and when the player is at that scene press "Flip this scene" in the side panel (or `V`, or `⇅` on its row in the scene list). The scene is flipped at once (within a fixed range, so doing it again restores it exactly; "Undo" or `Ctrl+Z` takes it back too) and is written to the output file when you press "Save"; the summary lists the matching CLI option (`--flip-scenes …`). "Possibly upside down" in the summary lists the scenes worth checking first, which the timeline shades yellow; press "Next to check" in the side panel (or `N`) to jump to the next one and play it, and press "Flip this scene" if it is upside down.
7. **Editing single actions**: in the Edit tab tick "Edit" (or press `E`): drag actions on the timeline (left/right changes the time, up/down the position), drag on empty space with the left button held to select several (`Shift` adds to the selection); selected points can be dragged together, adjusted with `↑` `↓` or deleted, `A` adds one at the playback position (or double-click empty space), `Delete` deletes, `↑` `↓` change the position (or hold and drag on the position bar on the right, and the video jumps to that action). "Undo" and "Redo" in the side panel (`Ctrl+Z`, `Ctrl+Y` or `Ctrl+Shift+Z`) take back and redo changes, flips included. **Every change (actions, axes, flipped scenes) is written to the output file only when you press "Save" (or `Ctrl+S`)**; the side panel shows how many changes are unsaved, and what is not saved yet is saved first before other files are loaded, another result is opened with "Edit", or the scenes are split again. When a scene's strokes are too small or too large, play to that scene and press `+` to enlarge or `-` to shrink (the "Size" button in the side panel works too; each press is ×1.25 or ×0.8, every stroke around its own midpoint, so motion that goes up and down is not pushed to the top or bottom). To make every stroke of a scene reach the same height, enter a position (0–100) under "Top" or "Bottom" in the side panel and press "Set" or `Enter`: the action at every peak (or valley) of the scene is set to that position and the points between move in proportion (the player remembers the number entered). With several points selected while editing, size and top/bottom change only the selected points. "Upside down (selection)" (`M`) works only on the selected points, within their own lowest and highest position, and does nothing when nothing is selected; to turn a whole scene over use "Flip this scene". "Details" in the side panel unfolds the rest of what is known about the scene (region, body parts, rotation, note, …). An edited output file is marked `hand_edited` in its metadata (the CLI cannot reproduce these changes).
8. **Several videos at once**: in the Batch tab choose several videos and press "Start batch"; they are processed one after another with the Generate tab's current settings, all into the same `out/webui/<time>/` folder. The result table lists each video's status, number of scenes, number of actions and the scenes that may be upside down; when one fails the reason is noted and the next one continues, and "Cancel" stops at the current one (finished ones are kept). To check, flip or edit one, select it under "Finished videos" and press "Open in the Edit tab"; it can then be previewed, flipped and edited in the Edit tab just like one made in the Generate tab.
9. The Output tab can download the scripts made before again, or clear them all.
10. **The Edit tab** loads the result that the Generate tab's "Edit" button hands over, or any video and funscript (for example a script from another tool or another person) to preview, edit and flip scenes. The "Load files" section is open until something is loaded and folds away afterwards; the line above says which video, script and source (Generate or Files) is open. In the video box the file dialog can pick a video and a funscript together (for example hold Ctrl and click two files) and they go into the two boxes; they can also be uploaded separately as before. Desktop mode has no upload: the video and the funscript each have a path box (drop a file, press "Choose…", or paste a path and press Enter; two files dropped together go into their own boxes), and a switch "Fill in the file of the same name" (on by default): choose a video and the funscript of the same name in its folder is filled in, choose a funscript and the video of the same name is; when none is found the other box is left as it is. With "Detect scene cuts" ticked (the default) scenes are split automatically when loading and listed in the side panel's scene list (click a row to jump to the scene, `⇅` flips it). When scenes are cut too finely or missed, adjust "Cut sensitivity" in the line above (lower cuts more easily; when the page opens it follows the Generate tab's setting), and release the slider or press "Split scenes again" to recompute at once, with no reload; the message lists the number of scenes when the sensitivity goes either way, and the scene list's notes mark where the cut strength is close to the threshold. When scenes are split again, earlier flips stay in the script, and what is not saved yet is saved first; scenes can only be split again for loaded files with scene detection on (not for a result handed over from the Generate tab). A load that takes long can be stopped with "Cancel loading"; to skip scene detection and treat the whole video as one scene untick "Detect scene cuts". Progress while loading updates once per percent.
11. **Multi-axis scripts**: besides the main axis (L0, stroke up-down) a script can have surge L1, sway L2, twist R0, roll R1, pitch R2, vibration V0, pump V1, valve A0, suck A1 and lube A2. The axes of one script are either one file per axis (the main axis is `video.funscript`, the others `video.surge.funscript`, `video.sway.funscript`, `video.twist.funscript`, `video.roll.funscript`, `video.pitch.funscript`, `video.vib.funscript`, `video.pump.funscript`, `video.valve.funscript`, `video.suck.funscript`, `video.lube.funscript`) or all in one file (the main axis in `actions`, the others in `axes`). The Edit tab loads both: every axis gets a strip under the timeline, in the same time window and with the same cursor, labelled with the axis and its current position; the other axes can be edited too (see the next paragraph); scene flips work on the main axis only. In upload mode select the main file and the axis files together in the funscript box; the desktop app has a "Files of the other axes" box, and with "Fill in the file of the same name" on, dropping the main file finds the axis files in its folder. A single file with several axes goes into the funscript box as it is.
    **Editing the other axes**: the player edits one axis at a time. The big timeline shows the current axis (its name is at the top left) and the other axes (the main axis too, when it is not the current one) are the strips below; all the editing tools (drag, add and delete points, size, upside down, tops and bottoms, `Ctrl+Z`) work on the current axis. Switch with the number keys `1`–`9` (`1` is the main axis, then L1, L2, R0, R1, R2... in that order), by clicking a strip's name on its left, or with the "Axis" dropdown in the side panel. While another axis is edited the big timeline draws the main axis faintly as a guide, with a faint vertical line at every action time of the main axis; a point added on another axis (double-click or `A`) or a single point dragged snaps in time to the nearest line (hold `Alt` to move freely). Other axes have three more tools: `F` "Follow stroke" turns the scene playing (the selected span when two or more points are selected while editing) into a copy that follows the main axis (the gain and direction are the Generate tab's settings, the defaults for files loaded in the Edit tab; the twist axis uses the same shape, not twist's bursts), `C` "Neutral" holds that span at 50 (no movement), and `G` "Add the stroke's points" adds a point of this axis at every action time of the main axis in that span that has none (at the axis's own position there, so the curve does not change). With "All other axes" ticked, follow, neutral, add points, paste and flip work on every other axis at once (one `Ctrl+Z` undoes them together); `V` on another axis turns only that axis's scene upside down (the main axis's flip is the scene flip). When the axes are derived from the main axis (Generate tab), the pitch and surge in the player follow your edits of the main axis at once (the twist and roll update when saved). The player of a script that has only the main axis can add axes too. `Ctrl+C` copies the points of the current axis in the scene playing (or the selected span) and `Ctrl+V` puts them on another axis over the same time, replacing its points there (any axis can be copied, the main axis too; pasting onto the main axis is not possible). The last item of the dropdown, "+ Add axis…", adds an axis the script does not have yet; it starts out following the stroke along its whole length, and `C` neutralizes the sections you do not want. The `Ctrl+Z` history is shared by all the axes and switches to the axis it undoes. When an axis is saved, a run of points at the same position (strokes where it does not move, e.g. the twist axis between its bursts) keeps only its first and last point: the motion is identical with far fewer points; to bring such a flat run back as one point per stroke, add them with `G` and drag. The main axis is never simplified. Press "Save" when done: for loaded files the Edit tab writes the main file, one file per axis and one file with all the axes (in `merged/`, downloading under the main file's name). In the Generate tab the axes are derived from the main axis and their strip labels say "auto"; an axis edited by hand is labelled "manual" and stays as it is, no later change of the main axis (edits, flips) overwrites it, and "Restore auto" in the side panel derives it again (after saving).
    **The Tools tab**, "Merge and split multi-axis scripts": the files are recognized when they go in; the files of the axes (one file per axis) show "Merge into one file", a single file with several axes shows "Split into one file per axis", and the axes are shown below first (wheel to zoom, drag to scroll). File names: a merge writes `name.funscript` (all the axes), a split writes `name.funscript` (the main axis) and `name.suffix.funscript` for each other axis; the files of the separate axes are never changed or deleted. When the work is done the file selection is cleared (the written files stay listed below), so the processed files are not analysed again. The desktop app also has: "Fill in the other files of a multi-axis script" (put in the main file or any axis file and the other axis files in the same folder are found), "Output" with "Write directly" in the original place (when an output has the name of an existing file, choose "Keep it": the original is renamed with `.backup` added, `.backup2`... when that is taken, or "Overwrite it"; the default keeps it) or "Save as" into another folder (a file of the same name already there is always kept as `.backup`). The upload mode (`webui`) has no original place: the files go to the server's output folder to download.

The generated scripts are kept in `out/webui/<time>/` (`data\out\<time>\` in the Windows portable build), named like the video (only characters a file name does not allow are replaced with underscores), so players can pair them automatically. "Retention days" in the Settings tab deletes expired outputs automatically (only folders named by time are deleted); the CLI can also clean up:

```bash
uv run funscript-gen clean-webui                       # delete by the retention days set in the web UI
uv run funscript-gen clean-webui --older-than-days 7   # delete those older than 7 days
uv run funscript-gen clean-webui --all                 # delete everything
```

Edit and preview player controls:

| Control | Function |
|---|---|
| Click the timeline / heat map | Jump to that time |
| Scroll the mouse wheel over the timeline | Zoom the time range shown (2–120 s) |
| Hold the right button and drag on the timeline | Scroll the timeline (drag right to see earlier, left to see later; the playing state returns when released) |
| `Space` | Play / pause |
| `←` `→` | Jump to the previous / next action |
| `Shift` + `←` `→` | 5 seconds back / forward |
| `,` `.` | One frame back / forward |
| `[` `]` | Slower / faster playback (0.25–2×, kept the next time the player opens) |
| `PageUp` `PageDown` | Jump to the start of the previous / next scene (the ◀ ▶ buttons in the Edit tab's side panel and the buttons in the Generate tab's info bar work too) |
| `N` | Jump to the next scene to check (possibly upside down) and play it |
| `E` | Editing on / off (the timeline gets a frame; Edit tab only, the keys are listed under "Keys" at the bottom of the side panel); while editing: drag an action to move it, drag on empty space to select several (`Shift`+click or drag adds to the selection; selected points move, adjust or delete together), `A` or `Insert` adds one at the playback position (or double-click empty space), `Delete` or `Backspace` deletes the selected points, `↑` `↓` change the position ±5 (with `Shift` ±1; or hold and drag on the position bar on the right), `Ctrl+Z` undoes, `Ctrl+Y` or `Ctrl+Shift+Z` redoes, `Esc` deselects, `←` `→` jump to and select the previous / next action |
| `-` `+` | Shrink / enlarge the strokes of the current scene (the selected points when several are selected) (×0.8 / ×1.25 each time, every stroke around its own midpoint; turns editing on, and "Save" must be pressed) |
| `M` | Turn the selected points upside down within their own lowest and highest position; does nothing when nothing is selected (turns editing on; `Ctrl+Z` undoes). When only a stretch of a long scene is upside down, box-select that stretch first; for a whole scene use `V` |
| `V` | Flip the current scene (the whole scene, within a fixed range; again restores it; written when "Save" is pressed) |
| `Ctrl+S` | Save every change (actions, axes, flipped scenes) |
| "Top" "Bottom" + "Set" or `Enter` | Set the action at every peak / valley of the current scene (the selected points when several are selected) to the position entered, and the points between move in proportion (turns editing on, and "Save" must be pressed) |
| `R` | Show / hide the analysis region (in the Generate tab's preview; a script loaded in the Edit tab has no analysis data and shows none) |

The keyboard needs the player to be clicked once first. The colours of the heat map stand for speed: blue is slow, red is fast.

### CLI

```bash
# Generate a script (output <video>.funscript by default)
uv run funscript-gen generate video.mp4

# Presets: user = the author's web UI settings ; the arguments after it override the preset
uv run funscript-gen generate video.mp4 --preset user
uv run funscript-gen generate video.mp4 --preset user --no-curve

# Output range 40–90, and also save debug data and a signal plot
uv run funscript-gen generate video.mp4 --range-low 40 --range-high 90 --debug

# Keep the rests at turning points, and add points on slower long strokes
uv run funscript-gen generate video.mp4 --dwell --curve

# Also write the pitch and surge axes derived from the stroke (video.pitch.funscript, video.surge.funscript)
uv run funscript-gen generate video.mp4 --pitch --surge

# Also write a twist axis (video.twist.funscript); --twist-shallow 100 twists on every stroke
uv run funscript-gen generate video.mp4 --twist

# Also write a roll axis (video.roll.funscript): follows how the active part rotates in the picture from each scene's initial axis, 50 where it does not rotate or no angle is measured
uv run funscript-gen generate video.mp4 --roll

# Turn off the direction checks from part boxes and stroke speed (faster; the part detection adds about half the time on the CPU)
uv run funscript-gen generate video.mp4 --no-part-sign --no-asym-sign

# Save the analysis, then recompute with other output settings (no decoding or AI calls again; changing an analysis setting is refused)
uv run funscript-gen generate video.mp4 --save-analysis video.analysis.pkl
# Note: .analysis.pkl is a pickle file; loading refuses calls other than the program's own data classes, but still open only files you made yourself
uv run funscript-gen render video.analysis.pkl -o video-40-90.funscript --range-low 40 --range-high 90

# Faster: optical flow on a 320-wide picture (about twice as fast, see the speed under "Known issues")
uv run funscript-gen generate video.mp4 --flow-width 320

# Override the AI's decisions by hand
uv run funscript-gen generate video.mp4 --mode flow --axis vertical --roi 0.3,0.4,0.7,0.8

# Several videos or a whole folder (-r includes subfolders): scripts are written beside each video, and videos that already have one are skipped
uv run funscript-gen batch ~/videos --preset user
uv run funscript-gen batch a.mp4 b.mkv ~/videos -r -o ~/scripts --overwrite   # all written to ~/scripts, those that exist are redone
uv run funscript-gen batch ~/videos --save-analysis   # also <name>.analysis.pkl beside each script, for `render` with other output settings

# Compare with a hand-made script
uv run funscript-gen compare reference.funscript video.funscript

# Send a few frames to the AI and see what it decides (writes an image with the regions marked, out/ai-check.jpg)
uv run funscript-gen ai-check video.mp4 --at 60

# Caches (the AI's answers, the part boxes, the videos' content hashes; the Settings tab of the web UI has a clear button too): see how big they are, and clear them (downloaded models are left alone; asking the AI again costs its time and the answers may differ slightly)
uv run funscript-gen cache info
uv run funscript-gen cache clear parts --older-than 30

# Video information
uv run funscript-gen info video.mp4

# The language of the messages (see "Language"), and the language packs
uv run funscript-gen --lang en generate video.mp4
uv run funscript-gen lang list
```

`uv run funscript-gen <command> --help` shows all arguments and their defaults. The settings of `batch` are the same as `generate`'s (except `--flip-scenes`: the scene numbers differ for each video, so to flip, run `generate` for that one separately); videos are found by extension (mp4, mkv, webm, mov, avi, etc.); after an interruption (`Ctrl+C`), running the same command again carries on with the videos that have no script yet, and with a failed video the exit code is 1.

#### Main arguments

| Argument | Default | Description |
|---|---|---|
| `--preset` | none | Start from a preset (`default`, `user`); the other arguments override the preset's values |
| `--save-analysis` | none | Also save the analysis to a file, for `render` to recompute with other output settings |
| `--ai/--no-ai` | on | Whether the AI analyses each scene (when off, the whole picture is analysed) |
| `--mode` | `auto` | `auto` (the same as flow) / `flow` / `pose` (skeletons, needs `uv sync --extra pose`) |
| `--focus` | `general` | `general` (the motion between the two people) / `hybrid` (also a target-region analysis, chosen per frame, experimental) |
| `--region-pick/--no-region-pick` | on | Let the AI pick the analysis region from candidates once more (general mode; not done when `--roi` is given) |
| `--contact-pick/--no-contact-pick` | on | Hybrid: when the AI thinks the contact part is most likely the hand and the mouth, follow the one that moves more (needs vLLM; not done on Ollama); `--contact-min-prob` (0.1) is the second one's minimum probability, below which they are not compared |
| `--stroke-range/--no-stroke-range` | on | Stroke range check; `--range-cap` (80) and `--range-floor` (20) are its limits |
| `--rest-empty/--no-rest-empty` | on | Scenes in which the AI sees nobody hold at the top |
| `--axis` / `--roi` | AI decides | Motion axis (`vertical` etc.) / analysis region `x1,y1,x2,y2` (0–1) |
| `--ref-a` / `--ref-b` | AI decides | The body parts the skeleton mode uses: `head` `shoulder` `wrist` `hip` `knee` `ankle` `torso` |
| `--chunk-align/--no-chunk-align` | on | The 20 s chunks of a long shot use a consistent stroke direction |
| `--part-sign/--no-part-sign` | on | Direction from the part boxes; a smaller `--part-sign-threshold` (0.2) flips more easily |
| `--asym-sign/--no-asym-sign` | on | Direction from stroke speed; `--asym-threshold` (0.5), `--asym-audio` (on), `--asym-audio-threshold` (0.2) |
| `--sound-hint` | off | Scenes whose sound onsets fall at the highs but were not flipped are listed as "possibly upside down" (mostly false alarms on new videos) |
| `--invert` | off | Flip upside down within the output range |
| `--flip-scenes` | none | Flip only these scenes, e.g. `0,3` (the numbers are in the scenes listed after generating, and the web UI's scene table) |
| `--range-low` / `--range-high` | 0 / 100 | The range of the output positions |
| `--amplitude` / `--gain` | `preserve` / 1.0 | Stroke size mode (`preserve` / `fill`) and the stroke multiplier of the keep-size mode |
| `--rhythm-filter/--no-rhythm-filter` | on | Rhythm filter (optical flow only) |
| `--max-speed` | 500 | Maximum speed (position units / s); the default is for an ordinary-servo OSR2, and with better servos it can be raised to 600 |
| `--freq-limit` / `--freq-max` / `--freq-min-scale` | 2.0 / 3.0 / 0.5 | Shrinking at high frequency: the frequency where shrinking starts, the frequency where it is smallest (Hz) and the smallest stroke ratio; `--freq-limit 0` turns it off |
| `--min-prominence` | 0.15 | Minimum stroke size (fraction of the local range); larger ignores small motion |
| `--dwell` / `--dwell-tol` / `--dwell-min-ms` | off / 0.05 / 200 | Keep the rests at turning points |
| `--hold` / `--hold-after-ms` | off / 1000 | Hold during pauses (the gap is also used to tell pauses in the high-frequency shrinking) |
| `--curve` / `--curve-after-ms` / `--curve-tol` | off / 600 / 5 | Add points on long strokes |
| `--bridge/--no-bridge` | on | Copy one stroke of the previous scene when the rhythm does not continue at a cut |
| `--scene-center/--no-scene-center` | off | Experimental: scenes without a clear rhythm are placed by the whole scene's range |
| `--pitch/--no-pitch`, `--pitch-gain` | off / 0.5 | Experimental: also write a pitch axis (R2): 50 − gain × stroke, derived from the stroke |
| `--surge/--no-surge`, `--surge-gain` | off / 0.35 | Experimental: also write a surge axis (L1), made the same way |
| `--twist/--no-twist`, `--twist-amount`, `--twist-shallow` | off / 25 / 30 | Experimental: also write a twist axis (R0): where at least two strokes in a row move at most `--twist-shallow` (0–100 of the output range), it twists back and forth once per stroke, `--twist-amount` either side of 50; 50 elsewhere |
| `--roll/--no-roll`, `--roll-gain`, `--roll-deadband` | off / 1 / 0 | Experimental: also write a roll axis (R1): how many degrees the active part's axis has turned from each scene's initial axis (when it first shows; the angle comes from the part detection's line between the two parts or from the direction of the optical flow inside the part box), `--roll-gain` points per degree (positive: the top turns to the right of the picture, at most 50 ± 30; the time where no angle is measured is 50, every scene starts at 50; any tilt makes roll, and `--roll-deadband` sets a dead band in degrees [default 0] below which a rotation does not count, to filter small measurement jitter); with `--roll` the analysis also detects, for scenes without part boxes, the seconds around where the active part shows, and computes the optical flow inside the part box where it shows (extra time on the first analysis; cached after that), and an analysis saved without `--roll` has no roll for those scenes |
| `--axes-follow` | opposite | How the pitch, surge and twist axes go against the stroke: `opposite` or `same` |
| `--axes-merged/--no-axes-merged` | off | Put the extra axes into the main file's `axes` instead of separate files (the web UI ignores it and offers both) |
| `--fps` / `--scene-threshold` | 30 / 30 | Analysis frame rate; scene cut sensitivity (lower cuts more easily) |
| `--flow-width` | 480 | The picture width of the optical flow computation (160–480); a portrait video narrower than this is not enlarged |
| `--flow-workers` / `--ai-workers` | half the CPU cores / 8 from `.env` | Optical flow jobs at the same time (each up to 5 s, the output does not change) / AI requests sent at once |
| `--compute` | `auto` | Compute on the GPU or the CPU: `auto` (a GPU when one is usable, otherwise the CPU) / `gpu` (when no usable GPU is found, say why and stop) / `cpu` |
| `--flow-compute` / `--part-compute` / `--pose-compute` | `auto` | GPU or CPU for optical flow, part detection and skeletons separately; `auto` follows `--compute` |
| `--debug` | off | Also write `.debug.json` and `.debug.png` |

Caches: the AI's answers are kept in `~/.cache/funscript-gen/ai/` and the part boxes in `~/.cache/funscript-gen/parts/`; both can simply be deleted (they are computed again next time).

### Language

The CLI messages, the web UI, the desktop app and the preview player come in Traditional Chinese (`zh-TW`) and English (`en`). Every text lives in a **language pack**, a `.toml` file named after the language code in the `lang` folder:

- **Choosing the language**: in the web UI (and the desktop app) the "語言 / Language" list at the top of the Settings tab; it takes effect at once, without a reload, and is remembered. On the CLI use `--lang en` (e.g. `funscript-gen --lang en generate video.mp4`) or the environment variable `FUNSCRIPT_GEN_LANG`. When nothing is chosen the system's language is used (English when there is no pack for it).
- **Where the packs are**: `lang/` in the program's folder (the Windows portable build: `lang\` beside `FunscriptGen.exe`; with Docker: `lang/` in the data folder), plus the packs built into the program. A file with the same code in `lang/` replaces the built-in pack. `funscript-gen lang list` lists the packs found.
- **Adding a language**: copy `lang/_template.toml` to `lang/<code>.toml` (for example `ja.toml`), fill in `code` and `name` (the language's own name, shown in the list) and write each text after its key. The comment lines above each key show the Traditional Chinese and English texts. A text left empty falls back to Traditional Chinese. Keep the `{placeholders}` and the Markdown / `<k>…</k>` markers, then check the file with `funscript-gen lang check lang/<code>.toml`. Press reload in the web UI and the new language is in the list.
- The text of an analysis note (for example "Region choice failed" in the scene table) is written in the language in use when the video is analysed; it does not change afterwards.

---

## Known issues and limitations

**High/low direction**
- **Front-view and first-person videos are often upside down for a whole video**: in such pictures moving up is the push in, while in a first-person top view it also moves up but is the pull back, and optical flow cannot tell them apart. The part boxes and the stroke speed check, both on by default, correct some of them; for the rest use the "possibly upside down" hints and the preview, `--invert` for a whole video that is upside down, and "Flip" for single scenes.
- **The direction of heavily cut videos is often wrong**: when every scene is only a second or two (for example some 3D animation) there is not enough information to judge the direction, which amounts to guessing.
- **The part boxes only work for scenes where the active part and the counterpart can be seen** (mouth contact, hand contact and rear view are not affected), and have been validated on anime only.
- **The "possibly upside down" hints from the sound (`--sound-hint`) are mostly false alarms on new videos**, so they are off by default.

**Accuracy**
- **The accuracy of long videos is clearly lower than of short ones**, and the depth of each stroke often differs from the hand-made script.
- **Scenes in which someone is in the picture but still keep outputting motion**; only scenes with nobody in them hold still.
- **Small motion on top of slow large motion is not caught**: in scenes without a clear rhythm whose strokes are fast and small (the hand-made script has 2–3 strokes per second, but the movement in the picture is mostly slow) the output has far fewer strokes than the hand-made script; this is common in new videos the program was not tuned on. Such scenes often have a region where the strokes can be measured, but there is no reliable evidence for the high/low direction, so there is no fix at the moment; correct them by hand in the preview.
- **The AI's judgement in the stroke range check is almost always "tip not seen"**, which amounts to setting every scene's upper limit to 80; for full strokes turn it off with `--no-stroke-range`.
- **Shrinking at high frequency is more conservative than hand-made scripts**: hand-made scripts shorten clearly only at 4 strokes per second; use `--freq-limit 0` when it is not wanted.
- **Bridging scene cuts** adds one extra stroke when the original stops or slows at the cut; use `--no-bridge` when it is not wanted.
- **The candidate region check sometimes switches to a worse region.**
- **Each scene (or 20 s chunk) uses one fixed analysis region**: when the subject moves a lot or the camera pans, the subject may leave the region. The preview shows the region analysed in each scene.
- **Optical flow cannot follow pictures without texture** (a plain background); large plain areas in animation may have a similar problem (not verified).
- **Full strokes are set by the big motions of the whole video**: when the whole video has only small motion, use `--gain` to make it smaller.
- **Multi-axis output is experimental; only pitch, surge and twist can be derived from the stroke** (`--pitch`, `--surge`, `--twist`): sway and the other axes are not output, and a derived axis is only as right as the stroke's direction. Roll (`--roll`) looks at the picture: it measures how many degrees the active part's axis has turned from the scene's initial axis, only where the active part stays in sight and the stroke direction is clear (about a third of the strokes' time has an angle, the rest is 50; the last measured value holds for 3 seconds before it goes back to 50); the points per degree, the sign and the accuracy are unverified (not compared with hand-made scripts). Twist goes where this program sees small strokes; authors often twist where this program writes big strokes, so it often lands in other places than in a hand-made script; `--twist-shallow 100` twists on every stroke.
- **An axis edited by hand is kept when the same video is generated again** (the main axis' hand-edited points are not: they depend on the settings that made them); scene flips work on the main axis only, so a manual axis does not flip with it, while derived axes are recomputed as usual.
- **Scene splitting only detects hard cuts**; fades and dissolves may not be detected, and a long shot's chunk boundaries may have fewer actions.

**AI**
- **Running the same video again may give slightly different results**: the AI's answers can differ when several requests are handled at once (answers are cached, so they are the same from the second time).
- **When the AI refuses or the connection fails** the whole picture is analysed instead, and the accuracy may drop. When the AI server cannot be reached before the run starts, the whole run goes without the AI and says so (in the summary in the web UI, in the terminal on the CLI); generating again after the backend is up uses the AI again.
- **Hybrid is only slightly better than the general mode**, but takes about twice the AI time.
- **Following the one that moves more when the hand and the mouth both touch** (`--contact-pick`) is on the whole a tie, and a few scenes get worse; when a scene seems to follow the wrong one, generate again with `--no-contact-pick` and compare.
- **The check for minors currently has no effect**; it does not skip any scene.

**Speed**
- A 2-minute video with 16 scenes takes about 23 s on a 12-core CPU (AI already cached, without the part check); without the cache the AI analysis takes about 30 s, running at the same time as the optical flow. A short video with only one or two scenes is also cut into small pieces and computed in parallel.
- The part check is very slow on the CPU (for a 3-minute video the time almost doubles) and its result is cached; a GPU can be used instead (see "Installation"), and when in a hurry turn it off with `--no-part-sign`.
- `--flow-width 320` is about twice as fast, but a video whose direction is unclear may change direction, so the default is 480.
- A computer with a GPU (OpenCL) computes optical flow on the GPU by default, and the script differs very slightly from one made on the CPU only; for exactly the same result as the CPU's, set optical flow to CPU under "Compute device" in the Settings tab.

**Web UI**
- Only one job is processed at a time; other requests wait in line.
- It is designed for one user and **has no login**; when it is opened to the LAN, anyone who can open the web UI can use it and can change the AI endpoint and key in the Settings tab (the key is never shown on the page, but it can be overwritten). Open it only on a trusted network.
- The AI settings, the remembered settings, the language and the retention days are kept on the server and shared by all browser tabs; options that no longer exist after an update, or numbers out of range, fall back to the defaults.
- The temporary files of uploaded videos are deleted after 2 days (a video uploaded earlier than that has to be uploaded again to generate again); when "Clear all" clears the outputs, a script that was just made and not downloaded yet is deleted too.
- In the Windows version, `FunscriptGen.exe` now and then stays in the Task Manager after the window is closed (being looked into): end it there.
- Dropping files and the file dialogs in desktop mode need the Windows WebView2 window; when desktop mode is opened in a browser (no WebView2) there is no file dialog and no dropping, only pasting paths.
- When a download link is clicked in the window of the desktop mode (the Windows build's `FunscriptGen.exe`), the file goes to the user's "Downloads" folder; to keep it beside the video use the option in the Settings tab, or "Open the output folder" in the Output tab.
- "Cancel" stops within about a second during the AI analysis; the AI requests already sent still finish on the server (their answers are cached). In the other steps it stops at the next progress update.
- The preview player only supports formats the browser can play (H.264 MP4 is recommended); a preview's link stops working after the server restarts. After changes in the Edit tab press "Save" (what is not saved is saved automatically before other files are loaded). While a result is open in the Edit tab, generating again in the Generate tab leaves the Edit tab on the old result until you press "Edit" again.
- Generating the same video again keeps the scenes you flipped by hand the last time (the same video is told by the file's content, so a moved or renamed copy still counts and another file under the same name does not): with the last analysis reused, the flipped scenes stay as they were; when an analysis setting changed and the scenes or the directions may differ, a scene is flipped again only if the new output still runs against the direction you chose (matched by output direction, not by scene number). Edits that were not saved are still lost.
- The player's own texts, and the analysis notes in the scene table, are made when the preview or the analysis is made, so after the language is changed they stay in the old language until the next one.

---

## Usage notice and disclaimer

- **Legal use and copyright**: Please only process videos that you have a legal right to use. You are solely responsible for ensuring that the videos you process and the `.funscript` files you generate comply with applicable laws and copyright regulations.
- **Age and content restriction (18+)**: This tool is designed for analysing motion in adult anime videos and is intended solely for adults of legal age in their jurisdiction. Using this tool on any unlawful content (including, without limitation, any content involving minors or non-consensual imagery) is **strictly prohibited**.
- **Hardware safety disclaimer**: Automatically generated `.funscript` files may contain fast movements or inverted directions. If you use generated scripts to drive any physical actuator or motorized device, always inspect the script in the preview player or your control software first and configure safe stroke limits and speed caps. This software is provided **"AS IS"**, without warranty of any kind, express or implied; the authors and contributors shall not be liable for any hardware damage, data loss or personal injury arising from the use of this software or its outputs.
- **Privacy and data flow**: This program collects no telemetry. Video decoding, optical flow and part detection all run locally on your machine; only sampled scene keyframes are sent to the AI endpoint you configure. Please use a self-hosted local or LAN server (vLLM or Ollama) and do not send private or copyrighted imagery to third-party commercial APIs.

## References and acknowledgements

- **Anime part detection model and preprocessing**: The part-box direction check (`--part-sign`) downloads DeepGHS's [`deepghs/anime_censor_detection`](https://huggingface.co/deepghs/anime_censor_detection) model from Hugging Face on first use (the model is not distributed in this repository); the YOLOv8 ONNX preprocessing and box decoding in `src/funscript_gen/tracking/parts.py` follow [`dghs-imgutils`](https://github.com/deepghs/imgutils) (MIT License).
- **Vision-language model and inference servers**: Defaults to the Qwen team's [`Qwen/Qwen3-VL-8B-Instruct`](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct) (Apache-2.0), served via [vLLM](https://github.com/vllm-project/vllm) or [Ollama](https://github.com/ollama/ollama).
- **Preview player inspiration**: The preview player's position bar, scrolling action timeline, speed heat map and keyboard controls were inspired by [OpenFunscripter (OFS)](https://github.com/OpenFunscripter/OFS).
- **Core open-source libraries**: Video decoding uses [PyAV](https://github.com/PyAV-Org/PyAV) (FFmpeg), optical flow and image processing use [OpenCV](https://opencv.org/), signal processing uses [NumPy](https://numpy.org/) and [SciPy](https://scipy.org/), part inference uses [ONNX Runtime](https://onnxruntime.ai/), the web UI and desktop window use [Gradio](https://www.gradio.app/) and [pywebview](https://pywebview.flowrl.com/), and the optional skeleton mode (`--extra pose`) uses [Ultralytics YOLO11-pose](https://github.com/ultralytics/ultralytics).

## Developed with Claude

This project was developed with Anthropic's **Claude (Claude Code)** across system architecture design, computer-vision and signal-processing experiments, CLI / Web UI / desktop app and preview player implementation, automated tests, internationalisation and documentation. See [DEVELOPMENT.md](DEVELOPMENT.md) and [PLAN.md](PLAN.md) for the architecture and full experiment logs.

## License

This project's source code is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE) (source-available, **not** open source as the OSI defines it):

- **Allowed**: personal use, research, hobby and education, and other noncommercial uses such as by nonprofits, educational institutions, charities and government bodies; you may modify and distribute it, but when distributing you must include the license terms and the copyright notice (`Required Notice`).
- **Commercial use is prohibited**: you may not use the software for a commercial purpose, for example as part of a paid product or service, selling it, or generating scripts for a fee. For commercial use, ask the author for a separate license (open an issue on GitHub).
- **Output files**: the `.funscript` files you generate with this software are yours; the license limits the software only. The rights in the videos, hand-made scripts and other material you generated them from still belong to their authors; see "Legal use and copyright" above.
- The license covers only this project's own code. Third-party packages and models are under their own licenses (some allow commercial use, some do not or only on conditions, for example the optional AGPL-3.0 package `ultralytics` and the models downloaded at runtime); check them before use.

Third-party open-source packages, components bundled in the Windows portable build, and external models downloaded at runtime (including the optional `--extra pose` dependency `ultralytics` under AGPL-3.0) remain under their respective licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details.
