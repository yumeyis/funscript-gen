"""Gradio web UI: upload a video, tune settings, download the funscript."""

from __future__ import annotations

import html
import inspect
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote

import gradio as gr

from funscript_gen.axes import (MERGED_DIR, rest_spans, axis_path, derive_axes, download_files, enabled, follow_table, merged_path,
                                save_both, simplify)
from funscript_gen.batch import VIDEO_SUFFIXES
from funscript_gen.devices import DeviceError
from funscript_gen.devices import check as check_devices
from funscript_gen.export.funscript import Funscript
from funscript_gen import i18n, multiaxis, ollama_setup
from funscript_gen.i18n import L, Late, column_headers, t  # noqa: F401 - L: the tests and the page reach it here
from funscript_gen.outputs import DEFAULT_CONFIG as DEFAULT_CLEANUP_FILE
from funscript_gen.outputs import OutputStore, beside_video, human_size, replaceable
from funscript_gen.paths import settings_file, webui_output_dir
from funscript_gen.options import (  # noqa: F401 - the tests reach BY_NAME, GROUPS, PRESETS here
    BY_NAME, GROUPS, PRESETS, UI_OPTIONS, OptionError, analysis_key, group_title, preset_label, resolve,
)
from funscript_gen.options import build as build_options
from funscript_gen.direction import carry_flips, flipped_scenes, toggle_flip
from funscript_gen.pipeline import (
    PipelineOptions, PipelineResult, generate, refinalize, render,
)
from funscript_gen.preview import AXIS_STRIP_PX, axes_viewer_html, iframe, player_html, scene_regions, viewer_height
from funscript_gen.video.decoder import probe
from funscript_gen.video.scenes import FrameDiffs, cut_strength, frame_diffs, split_scenes

OUTPUT_DIR = webui_output_dir()
SHUTDOWN_TIMEOUT_S = 2  # Ctrl+C: how long a request still running may hold up the exit


def bbox_choices() -> list[tuple[str, str]]:
    return [(t("web.bbox.auto"), ""), (t("web.bbox.rel1000"), "rel1000"), (t("web.bbox.abs"), "abs")]


def backend_choices() -> list[tuple[str, str]]:
    return [(t("web.backend.openai"), "openai"), ("Ollama", "ollama")]



# Components whose text comes from the language pack, with the attributes that do (each a Late, looked up again when
# the language changes): ui() builds and records them, translations() is the update that makes them follow the
# language. build() starts the list over.
_translated: list[tuple[object, dict[str, Late]]] = []


def ui(cls, *args, **kwargs):
    """cls(*args, **kwargs), the Late values among the keyword arguments resolved now and again by translations()."""
    late = {k: v for k, v in kwargs.items() if isinstance(v, Late)}
    component = cls(*args, **{**kwargs, **{k: v() for k, v in late.items()}})
    if late:
        _translated.append((component, late))
    return component


def translations() -> list:
    """gr.update per recorded component (same order as in `translated_components`), in the chosen language."""
    return [gr.update(**{k: v() for k, v in late.items()}) for _, late in _translated]


def translated_components() -> list:
    return [c for c, _ in _translated]


# Characters that are invalid in file names on Windows or Unix, plus control characters.
_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def output_stem(stem: str) -> str:
    """Keep the video's name (spaces included) so players pair the script with the video."""
    return _UNSAFE_FILENAME.sub("_", stem)[:150].strip(" .") or "video"


# AI backend settings shared by every job; loaded from .env and changed in the 設定 tab.
_settings = None


def current_settings():
    global _settings
    if _settings is None:
        from funscript_gen.config import Settings

        _settings = Settings()
    return _settings


def _settings_from_form(base_url: str, api_key: str, model: str, bbox_format: str, concurrency=None, backend=None,
                        num_ctx=None):
    """Form values -> Settings. An empty key field keeps the saved key (it is never sent to the browser)."""
    cur = current_settings()
    base_url = (base_url or "").strip()
    if not base_url.startswith(("http://", "https://")):
        raise gr.Error(t("web.err.url_scheme"))
    return cur.model_copy(update={
        "vllm_base_url": base_url,
        "vllm_api_key": api_key.strip() if api_key and api_key.strip() else cur.vllm_api_key,
        "vllm_model": (model or "").strip() or cur.vllm_model,
        "vllm_bbox_format": bbox_format or "",
        "vllm_concurrency": int(concurrency) if concurrency else cur.vllm_concurrency,
        "vllm_backend": backend or cur.vllm_backend,
        "vllm_num_ctx": int(num_ctx) if num_ctx else cur.vllm_num_ctx,
    })


def _ai_status(s) -> str:
    key = t("web.key_set") if s.vllm_api_key else t("web.key_unset")
    backend = t("web.ollama_prefix") if s.vllm_backend == "ollama" else ""
    return t("web.ai_status", backend=backend, url=s.vllm_base_url, model=s.vllm_model, key=key)


def fetch_models(base_url, api_key, model, bbox_format, concurrency=None, backend=None, num_ctx=None):
    from funscript_gen.config import list_models

    s = _settings_from_form(base_url, api_key, model, bbox_format, concurrency, backend, num_ctx)
    try:
        models = list_models(s)
    except Exception as e:  # noqa: BLE001 - shown to the user verbatim
        raise gr.Error(t("web.err.models_failed", e=e))
    value = s.vllm_model if s.vllm_model in models else (models[0] if models else s.vllm_model)
    return gr.update(choices=models, value=value), t("web.models_fetched", n=len(models))


DEFAULT_URLS = {"openai": "http://127.0.0.1:8000/v1", "ollama": "http://127.0.0.1:11434"}


def _url_placeholder(backend: str) -> str:
    return DEFAULT_URLS[backend].replace("127.0.0.1", t("web.host"))


def backend_changed(backend: str, base_url: str):
    """Swap an untouched default URL for the new backend's default; the context length and the one-click Ollama
    section only apply to Ollama."""
    url = DEFAULT_URLS[backend] if (base_url or "").strip() in ("", *DEFAULT_URLS.values()) else base_url
    placeholder = _url_placeholder(backend)
    show = gr.update(visible=backend == "ollama")
    return gr.update(value=url, placeholder=placeholder), show, show


def ollama_mode_choices() -> list[tuple[str, str]]:
    osu = ollama_setup

    return [(t(f"web.ollama.mode_{m}") + ("" if osu.available(m) else t("web.ollama.not_found")), m)
            for m in osu.MODES]


def ollama_status() -> str:
    try:
        return "\n".join(f"- {line}" for line in ollama_setup.status())
    except Exception as e:  # noqa: BLE001 - shown to the user verbatim
        return f"❌ {e}"


def ask_ollama_clear(show: bool):
    return gr.update(visible=show)


def clear_ollama():
    """Remove the Docker container, volume and image that the one-click run created."""
    lines = []
    try:
        lines += ollama_setup.remove_docker()
    except ollama_setup.SetupError as e:
        lines.append(f"❌ {e}")
    return "\n".join(f"- {line}" for line in lines), gr.update(visible=False)


def run_ollama(mode, model, concurrency=None):
    """One-click Ollama: start it, pull the model, then point the AI settings at it and save them (a generator)."""
    global _settings
    from funscript_gen.config import save_env

    osu = ollama_setup

    keep = gr.update()
    try:
        for text in osu.setup(mode, model):
            yield text, keep, keep, keep, keep, keep
    except osu.SetupError as e:
        yield f"❌ {e}", keep, keep, keep, keep, keep
        return
    cur = current_settings()
    s = cur.model_copy(update={
        "vllm_backend": "ollama", "vllm_base_url": osu.LOCAL_URL, "vllm_model": model.strip(),
        "vllm_concurrency": int(concurrency) if concurrency else cur.vllm_concurrency,
    })
    save_env(s)
    _settings = s
    yield (t("web.ollama.done", url=s.vllm_base_url, model=s.vllm_model),
           gr.update(value=s.vllm_base_url), gr.update(choices=[s.vllm_model], value=s.vllm_model),
           _ai_status(s), gr.update(value="ollama"), gr.update(visible=True))


def save_settings(base_url, api_key, model, bbox_format, concurrency=None, backend=None, num_ctx=None):
    global _settings
    from funscript_gen.config import save_env

    s = _settings_from_form(base_url, api_key, model, bbox_format, concurrency, backend, num_ctx)
    save_env(s)
    _settings = s
    return t("web.saved_env", time=time.strftime('%H:%M:%S')), _ai_status(s), gr.update(value="")


LANG_KEY = "lang"  # the language chosen in the settings tab, remembered in the same file as the form


def saved_language() -> str | None:
    value = load_last_form().get(LANG_KEY)
    return value if isinstance(value, str) else None


def language_update():
    """The language list (packs are read again, so a file added to lang/ shows up), the chosen one and its help."""
    return gr.update(choices=i18n.choices(), value=i18n.current(), info=t("web.set.lang_info"))


def pick_language(code: str):
    """The language list changed: use that language, remember it, and update every text."""
    i18n.set_language(code)
    remember_settings_tab({LANG_KEY: i18n.current()})
    return apply_language()


def apply_language():
    """Updates for `language_outputs()`: the recorded components, the language list, and the texts that are made when
    a result or a status is shown."""
    status = output_status()
    return [*translations(), language_update(), _ai_status(current_settings()), status, status, output_list_html()]


# Generated scripts: kept in OUTPUT_DIR/<time>/, deleted by age (設定 tab) or by hand.
_cleanup_file: Path = DEFAULT_CLEANUP_FILE


def output_store() -> OutputStore:
    return OutputStore(OUTPUT_DIR, _cleanup_file)  # OUTPUT_DIR may be changed by the CLI after import


def output_status() -> str:
    store = output_store()
    u = store.usage()
    days = store.retention_days
    rule = t("web.out.auto_delete", days=days) if days else t("web.out.no_auto_delete")
    return t("web.out.status", folder=OUTPUT_DIR, runs=u.runs, size=human_size(u.bytes), rule=rule)


def output_rows() -> list[tuple[str, str, Path]]:
    """(job folder, file name, path) for every output file, newest job first."""
    store = output_store()
    rows = []
    for f in store.files():
        run, *name = f.relative_to(store.root).parts
        rows.append((run, "/".join(name), f))
    return rows


def download_url(path: Path) -> str:
    # Gradio's own file route: it only serves files under allowed_paths (OUTPUT_DIR).
    return "gradio_api/file=" + quote(str(path.resolve()))


def output_list_html() -> str:
    rows = output_rows()
    if not rows:
        return t("web.out.empty")
    body = []
    for run, name, path in rows:
        st = path.stat()
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
        link = (f'<a href="{html.escape(download_url(path))}" download="{html.escape(path.name)}">'
                f"{html.escape(name)}</a>")
        body.append(f"<tr><td>{link}</td><td>{html.escape(run)}</td><td>{human_size(st.st_size)}</td>"
                    f"<td>{when}</td></tr>")
    head = "".join(f"<th>{html.escape(t(k))}</th>" for k in
                   ("web.out.col_file", "web.out.col_folder", "web.out.col_size", "web.out.col_modified"))
    return f'<table style="width:100%"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def refresh_outputs():
    status = output_status()
    return status, status, output_list_html()


def save_retention(days):
    try:
        output_store().set_retention_days(int(days or 0))
    except ValueError as e:
        raise gr.Error(str(e))
    freed = output_store().purge_expired()
    note = t("web.out.expired_note", runs=freed.runs, size=human_size(freed.bytes)) if freed.runs else ""
    return (t("web.saved", time=time.strftime('%H:%M:%S'), note=note), *refresh_outputs())


def _deleted(freed) -> str:
    return t("web.out.deleted", runs=freed.runs, size=human_size(freed.bytes), time=time.strftime('%H:%M:%S'))


def delete_expired(days):
    days = int(days or 0)
    if days <= 0:
        raise gr.Error(t("web.err.days_positive"))
    return (_deleted(output_store().purge(days)), *refresh_outputs())


def clear_outputs():
    return (_deleted(output_store().purge(None)), *refresh_outputs(), gr.update(visible=False))


def cache_status() -> str:
    from funscript_gen import cache

    rows = [u for u in cache.usage() if u.clearable]
    return t("web.set.cache_status", folder=cache.root(), files=sum(u.files for u in rows),
             size=human_size(sum(u.size for u in rows)))


def clear_cache():
    from funscript_gen import cache

    files, size = cache.clear(list(cache.CLEARABLE))
    return (t("web.set.cache_cleared", files=files, size=human_size(size), time=time.strftime('%H:%M:%S')),
            cache_status())


def ask_clear(show: bool):
    return gr.update(visible=show)


# Files by their path on this computer (the desktop app, `funscript-gen app`): the 產生, 批次 and 預覽 tabs take a
# path (typed, dropped on the box, or chosen in the native dialog) instead of an upload, so a file is read where it
# is and the script can also be written beside the video. Off for `webui`, which may serve other machines.
LOCAL_FILES = False
# Whether the app opens a window with a native file dialog (known before the page is built; the window comes later).
NATIVE_DIALOGS = False
# The app's native file dialog: pick_files(kind) with kind "video", "videos", "script", "scripts" or "folder" returns
# the paths.
pick_files = None
def video_file_types() -> tuple[str, str]:
    return (t("web.file_types.video", types=";".join(f"*{s}" for s in sorted(VIDEO_SUFFIXES))),
            t("web.file_types.all"))


def script_file_types() -> tuple[str, str]:
    return (t("web.file_types.script", types=";".join(f"*{s}" for s in sorted(SCRIPT_SUFFIXES))),
            t("web.file_types.all"))


def clean_path(text: str | Path | None) -> str:
    """A path as typed or pasted: no spaces around it and no quotes (Explorer's "copy as path" adds them)."""
    return str(text or "").strip().strip('"').strip()


def local_video(path: str | Path | None) -> Path | None:
    """A local path box that names a video: the file, None when the box is empty."""
    if not clean_path(path):
        return None
    if not LOCAL_FILES:
        raise gr.Error(t("web.err.no_local_paths"))
    video = Path(clean_path(path)).expanduser()
    if not video.is_file():
        raise gr.Error(t("web.err.video_not_found", video=video))
    return video


def local_script(path: str | Path | None) -> Path | None:
    """A local path box that names a funscript: the file, None when the box is empty."""
    if not clean_path(path):
        return None
    if not LOCAL_FILES:
        raise gr.Error(t("web.err.no_local_paths"))
    script = Path(clean_path(path)).expanduser()
    if not script.is_file():
        raise gr.Error(t("web.err.script_not_found", script=script))
    return script


def local_videos(text: str | None) -> list[Path]:
    """The 批次 tab's local path box: one video or folder per line, folders expanded to the videos in them."""
    from funscript_gen.batch import find_videos

    lines = [line.strip().strip('"') for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return []
    if not LOCAL_FILES:
        raise gr.Error(t("web.err.no_local_paths"))
    missing = [line for line in lines if not Path(line).expanduser().exists()]
    if missing:
        raise gr.Error(t("web.err.not_found", names=t("sep.list").join(missing)))
    return find_videos(Path(line).expanduser() for line in lines)


# The boxes of local paths, by the zone that drops and 選擇… buttons name them (the order of box_updates).
BOXES = ("gen-video", "gen-ref", "batch", "pv-video", "pv-script", "pv-ref", "pv-axes", "tool-in", "tool-out")
SCRIPT_SUFFIXES = {".funscript", ".json"}


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_SUFFIXES


def is_script(path: Path) -> bool:
    return path.suffix.lower() in SCRIPT_SUFFIXES


def sibling(path: Path, kind: str) -> Path | None:
    """The file named like `path` (same name, other suffix) in its folder: its script (kind "script", .funscript
    before .json) or its video (kind "video"). An exact-case name is preferred, Windows names are not case-sensitive."""
    try:
        files = [f for f in path.parent.iterdir() if f.is_file()]
    except OSError:
        return None
    ok = is_script if kind == "script" else is_video
    same = [f for f in files if ok(f) and f.stem.casefold() == path.stem.casefold()]
    return min(same, key=lambda f: (f.stem != path.stem, f.suffix.lower() != ".funscript", f.name.lower()),
               default=None)


def pick_scripts(scripts: list[Path], video: Path | None = None, auto: bool = False) -> tuple[Path | None, list[Path], int]:
    """(the main script, its axis files, how many files `auto` brought in) among scripts given together: the main
    script is the one named like the video, else the first without an axis in its name; the axis files are the ones
    of its name (the files beside them too with `auto`, see multiaxis.expand). A single axis file is a script as it is."""
    full = multiaxis.expand(scripts) if auto else list(scripts)
    def axis_of(f: Path) -> str | None:
        return multiaxis.split_name(f)[1]

    mains = [f for f in full if axis_of(f) is None]
    axes = [f for f in full if axis_of(f) is not None]
    main = next((f for f in mains if video and f.stem == video.stem), mains[0] if mains else None)
    if main is None:
        return (axes[0], [], 0) if axes else (None, [], 0)
    if len(mains) > 1:  # several scripts: the axes of the one chosen
        axes = [f for f in axes if multiaxis.split_name(f)[0].casefold() == main.stem.casefold()]
    axes.sort(key=lambda f: multiaxis.AXIS_IDS.index(axis_of(f)))  # in the order of the axes, whatever came first
    return main, axes, len(full) - len(scripts)


def dropped(zone: str, paths, batch_text: str = "", auto: bool = False) -> tuple[dict[str, str], str, bool]:
    """What files given for `zone` (dropped on it, or chosen by its 選擇… button or typed in its box) change:
    ({box: its new text}, a note, whether anything was taken). The 預覽 tab takes a video and a script from any of its
    boxes (so a pair dropped together goes to both); with `auto` the one that is missing is the file of the same name
    beside the other. The 批次 box gets the videos and folders added to its lines (`batch_text`)."""
    files = [Path(clean_path(p)).expanduser() for p in paths if clean_path(p)]
    missing = [f for f in files if not f.exists()]
    files = [f for f in files if f.exists()]
    if missing:
        return {}, t("web.err.not_found", names=t("sep.list").join(str(f) for f in missing)), False
    videos, scripts = [f for f in files if is_video(f)], [f for f in files if is_script(f)]
    if zone == "batch":
        take = [f for f in files if f.is_dir() or is_video(f)]
        lines = [line for line in batch_text.splitlines() if line.strip()]
        lines += [str(f) for f in take if str(f) not in lines]
        return ({"batch": "\n".join(lines)}, "", True) if take else ({}, t("web.drop.not_videos"), False)
    if zone == "tool-in":  # the files of the 工具 tab replace what was there; with `auto` the rest of each script comes too
        take = [f for f in files if f.is_file() and is_script(f)]
        if not take:
            return {}, t("web.drop.not_script"), False
        take = multiaxis.expand(take) if auto else take
        return {"tool-in": "\n".join(str(f) for f in take)}, "", True
    if zone == "tool-out":
        folders = [f for f in files if f.is_dir()]
        return ({"tool-out": str(folders[0])}, "", True) if folders else ({}, t("web.drop.not_folder"), False)
    if zone == "pv-axes":
        return ({"pv-axes": "\n".join(str(f) for f in scripts)}, "", True) if scripts else ({}, t("web.drop.not_script"), False)
    if zone == "gen-video":
        return ({"gen-video": str(videos[0])}, "", True) if videos else ({}, t("web.drop.not_video"), False)
    if zone in ("gen-ref", "pv-ref"):
        return ({zone: str(scripts[0])}, "", True) if scripts else ({}, t("web.drop.not_script"), False)
    # 預覽: pv-video / pv-script
    if not videos and not scripts:
        return {}, t("web.drop.not_video_or_script"), False
    video = videos[0] if videos else None
    script, axes, _ = pick_scripts(scripts, video)
    note = ""
    if video and script:
        note = t("web.pv.picked_both", video=video.name, script=script.name)
    elif video and len(videos) > 1:
        note = t("web.pv.picked_one", video=video.name)
    elif script and not video:
        note = t("web.pv.picked_script", script=script.name)
    if auto and video and not script:
        script = sibling(video, "script")
        note = (t("web.pv.auto_script", script=script.name) if script
                else t("web.pv.auto_no_script", video=video.name))
    elif auto and script and not video:
        video = sibling(script, "video")
        note = (t("web.pv.auto_video", video=video.name) if video
                else t("web.pv.auto_no_video", script=script.name))
    if auto and script:  # the axis files beside the script (also those of a script that came in as the video's)
        script, axes, brought = pick_scripts([script, *axes], video, True)
        if brought:
            note += t("sep.note") + t("web.pv.auto_axes", n=brought)
    out = {}
    if video:
        out["pv-video"] = str(video)
    if script:
        out["pv-script"] = str(script)
        out["pv-axes"] = "\n".join(str(f) for f in axes)  # the axes of the script before do not belong to this one
    return out, note, True


def box_updates(changes: dict[str, str], note: str = "", ok: bool = True) -> list:
    """The outputs of the handlers below: one update per box in BOXES, then the 預覽 tab's message. A note when
    nothing was taken is shown as a warning."""
    if note and not ok:
        gr.Warning(note)
        note = ""
    return [*(gr.update(value=changes[k]) if k in changes else gr.update() for k in BOXES),
            gr.update(value=note) if note else gr.update()]


def choose(zone: str, kind: str, batch_text: str = "", auto: bool = False):
    """A 選擇… button: the native dialog (kind "video", "videos", "script", "scripts" or "folder"), then as if dropped."""
    if pick_files is None:
        raise gr.Error(t("web.err.no_dialog"))
    chosen = pick_files(kind)
    return box_updates(*dropped(zone, chosen, batch_text, auto)) if chosen else box_updates({})


def drop_arrived(payload: str | None, batch_text: str = "", auto: bool = False, tool_auto: bool = False):
    """Files dropped on the window: the page's script (UI_JS) puts {"zone", "paths", "n"} in the hidden box."""
    try:
        data = json.loads(payload or "")
        zone, paths = data["zone"], data["paths"]
    except (ValueError, KeyError, TypeError):
        return box_updates({})
    if zone not in BOXES:
        return box_updates({})
    return box_updates(*dropped(zone, paths, batch_text, tool_auto if zone.startswith("tool-") else auto))


def typed(zone: str, text: str, batch_text: str = "", auto: bool = False):
    """Enter in a path box: the same as a drop of that path (so 預覽 can bring in the file of the same name)."""
    if not clean_path(text):
        return box_updates({})
    return box_updates(*dropped(zone, [text], batch_text, auto))


def beside_copy(video: Path, lines: list[str]) -> Path | None:
    """Where a local video's script is also written when the 設定 tab asks for it (None: not asked, or the name is
    taken by a script funscript-gen did not make; `lines` then gets a note)."""
    if not output_store().beside_video:
        return None
    target = beside_video(video)
    if not replaceable(target):
        lines.append(t("web.beside_exists", name=target.name))
        return None
    lines.append(t("web.beside_copy", target=target))
    return target


def save_beside(on: bool) -> str:
    output_store().set_beside_video(on)
    return (t("web.beside_on", time=time.strftime('%H:%M:%S')) if on
            else t("web.beside_off", time=time.strftime('%H:%M:%S')))


def open_output_dir() -> str:
    import subprocess
    import sys

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(OUTPUT_DIR)  # noqa: S606 - the app's own folder
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(OUTPUT_DIR)])
    return t("web.out.opened", folder=OUTPUT_DIR)


def toggle_reference(enabled: bool):
    return gr.update(visible=enabled), gr.update(visible=enabled)


# Last-used 產生 settings: saved on every 產生 click, restored when the page opens. Shared by every
# browser (it is a server-side file), like the AI settings; uploaded files are never remembered.
DEFAULT_LAST_FILE = settings_file(".webui-last.json")
_last_file: Path = DEFAULT_LAST_FILE


def load_last_form() -> dict:
    try:
        data = json.loads(_last_file.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_settings_tab(values: dict) -> None:
    """A change of the 設定 tab's options (SETTINGS_TAB_GROUPS): remembered at once, without the 產生 form's
    unsaved values."""
    save_last_form(load_last_form() | values)


def remember_form(values: dict) -> None:
    """The 產生 form's values, replacing the remembered ones except the language (not part of the form)."""
    kept = {k: v for k, v in load_last_form().items() if k == LANG_KEY}
    save_last_form(kept | values)


def save_last_form(values: dict) -> None:
    tmp = _last_file.with_name(_last_file.name + ".tmp")
    tmp.write_text(json.dumps(values, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, _last_file)


def valid_form_value(component, value) -> bool:
    """A saved value that still fits the component (choices or slider range may change between versions)."""
    if isinstance(component, gr.Checkbox):
        return isinstance(value, bool)
    if isinstance(component, (gr.Radio, gr.Dropdown)):
        return value in [c[1] if isinstance(c, tuple) else c for c in component.choices]
    if isinstance(component, gr.Slider):
        return isinstance(value, (int, float)) and not isinstance(value, bool) \
            and component.minimum <= value <= component.maximum
    if isinstance(component, gr.Textbox):
        return isinstance(value, str)
    return False


def restore_form(form: dict, saved: dict) -> list:
    """gr.update per component: the saved value when it is still valid, otherwise leave it as is."""
    return [gr.update(value=saved[k]) if k in saved and valid_form_value(c, saved[k]) else gr.update()
            for k, c in form.items()]

# Files the preview player may stream, by unguessable token. Served by our own /media route
# (with HTTP Range support so the video can seek) instead of hand-building Gradio file URLs.
MEDIA: dict[str, Path] = {}


def register_media(path: str | Path) -> str:
    path = Path(path).resolve()
    for token, known in MEDIA.items():
        if known == path:
            return f"/media/{token}"
    token = secrets.token_urlsafe(24)
    MEDIA[token] = path
    return f"/media/{token}"


# The height of the 編輯 tab's player: the window less what is above it (header, tabs, the source row) and what is below
# (the output files), so that the whole editor is in view. Not smaller than a window the editor can still be used in.
EDIT_PLAYER_HEIGHT = "calc(100vh - 236px)"
EDIT_PLAYER_MIN_PX = 480


def preview(video: Path, script: Funscript, reference: Funscript | None = None, scene_list=None,
            start_ms: float = 0.0, play: bool = False, checks: list[int] | None = None,
            regions: dict[int, dict] | None = None, axes: dict[str, Funscript] | None = None,
            unsure: list[int] | None = None, manual_axes: set[str] | None = None,
            opts: PipelineOptions | None = None, auto: bool = False, editable: bool = False,
            scene_info: dict[int, dict[str, str]] | None = None, flip_range: tuple[int, int] | None = None,
            can_rescene: bool = False, rest_spans: list[tuple[float, float]] | None = None) -> str:
    """The player for `script` and its other axes. `auto`: the axes come from the 產生 tab, where the ones not edited
    by hand are derived again at every save (`opts` are its settings, `manual_axes` the axes edited by hand); without
    it (files loaded in the 編輯 tab) every axis is the user's own file. `editable`: the 編輯 tab's player, with the
    editing tools, the scene panel and a layout that fits the window; the 產生 tab's player only shows."""
    try:
        fps = probe(video).fps
    except Exception:  # noqa: BLE001 - only used for frame stepping
        fps = 30.0
    opts = opts or PipelineOptions()
    doc = player_html(register_media(video), script, reference, fps=fps, scene_list=scene_list,
                      start_ms=start_ms, play=play, checks=checks, unsure=unsure, regions=regions, axes=axes,
                      manual_axes=manual_axes, axis_follow=follow_table(opts), rest_spans=rest_spans,
                      auto_axes=[a for a, _ in enabled(opts)] if auto else None, editable=editable,
                      scene_info=scene_info, flip_range=flip_range, can_rescene=can_rescene)
    if editable:
        return iframe(doc, height=EDIT_PLAYER_HEIGHT, min_height=EDIT_PLAYER_MIN_PX)
    return iframe(doc, height=880 + AXIS_STRIP_PX * len(axes or {}))


# The 產生 tab's player is read-only; the 編輯 tab's buttons read where the video is and the edits made in the player
# (getEdits: {"axes": {"L0": [[at, pos], ...], ...}, "relink": [...], "flips": [scene numbers whose direction differs
# from the saved one], "main_hand": whether the main axis was edited by something other than a flip}, null when
# unchanged), from the player's iframe (srcdoc: same origin). `at` is the position of the time among the handler's
# inputs, followed by whether it plays and the edits; the other inputs (states, a threshold) pass through. A state
# input is replaced on the server by the session's own value whatever is returned for it.
def player_js(elem_id: str, at: int = 1) -> str:
    return """(...a) => {{
  const f = document.querySelector('#{id} iframe');
  const w = f && f.contentWindow;
  const v = w && w.document.getElementById('video');
  const e = w && w.getEdits ? w.getEdits() : null;
  a[{at}] = v ? v.currentTime * 1000 : -1;
  a[{at1}] = v ? !v.paused : false;
  a[{at2}] = e ? JSON.stringify(e) : "";
  return a;
}}""".format(id=elem_id, at=at, at1=at + 1, at2=at + 2)


@dataclass
class AxisEdits:
    """What a player's getEdits holds: the main axis if it was edited (a flipped scene is mirrored in it), the other
    axes edited (by axis id), the axes to give back to the automatic derivation (產生 tab's jobs only), the scenes
    whose flip changed since the last save and whether the main axis was edited by hand apart from the flips."""
    main: list | None = None
    axes: dict[str, list] = field(default_factory=dict)
    relink: set[str] = field(default_factory=set)
    flips: set[int] = field(default_factory=set)
    main_hand: bool = False

    def __bool__(self) -> bool:
        return self.main is not None or bool(self.axes) or bool(self.relink) or bool(self.flips)

    def count(self) -> int:
        """How many things were edited: the actions over all the axes, and the scenes flipped."""
        return len(self.main or []) + sum(len(a) for a in self.axes.values()) + len(self.flips)


def _edited_actions(pairs) -> list:
    from funscript_gen.export.funscript import Action

    acts = {int(round(float(at))): int(round(min(100.0, max(0.0, float(pos))))) for at, pos in pairs if float(at) >= 0}
    return [Action(at, pos) for at, pos in sorted(acts.items())]


def parse_axis_edits(payload: str | None) -> AxisEdits:
    """The edits of a player (JSON {"axes": {"L0": [[at ms, pos], ...], "R2": ...}, "relink": ["L1"], "flips": [3],
    "main_hand": true}; the old [[at, pos], ...] is the main axis alone): each axis sorted, positions within 0..100, one
    action per time. Axes the program does not know are left out."""
    if not payload:
        return AxisEdits()
    try:
        data = json.loads(payload)
        if isinstance(data, list):
            return AxisEdits(main=_edited_actions(data))
        edits = AxisEdits()
        for axis, pairs in (data.get("axes") or {}).items():
            if axis == multiaxis.MAIN_AXIS:
                edits.main = _edited_actions(pairs)
            elif axis in multiaxis.AXIS_SUFFIX:
                edits.axes[axis] = _edited_actions(pairs)
        edits.relink = {a for a in data.get("relink") or [] if a in multiaxis.AXIS_SUFFIX}
        edits.flips = {int(k) for k in data.get("flips") or []}
        edits.main_hand = bool(data.get("main_hand"))
    except (ValueError, TypeError, AttributeError) as e:
        raise gr.Error(t("web.err.edits_unreadable", e=e))
    return edits


def parse_edits(payload: str | None) -> list | None:
    """The actions edited in a player for the main axis, sorted, positions within 0..100, one per time; None when it
    was not edited."""
    return parse_axis_edits(payload).main


def hand_edited(script: Funscript, actions: list) -> Funscript:
    """`script` with its actions replaced by hand, marked in its metadata (the CLI cannot reproduce it)."""
    meta = dict(script.metadata)
    meta["funscript_gen"] = {**meta.get("funscript_gen", {}), "hand_edited": True}
    return Funscript(actions, script.inverted, script.range, meta).normalized()


@dataclass
class PreviewJob:
    """編輯 tab, files loaded: the script and its scenes, so a scene can be flipped."""
    video: Path
    script: Funscript
    reference: Funscript | None
    starts: list[float]  # scene start times (ms), numbered like the 產生 tab's scenes
    ends: list[float]
    lo: int  # positions are mirrored within the script's own range, fixed at load so flips undo exactly
    hi: int
    name: str
    flipped: set[int] = field(default_factory=set)
    out_path: Path | None = None
    diffs: FrameDiffs | None = None  # kept to split the scenes again at another threshold without decoding
    threshold: float = 30.0
    continued: list[bool] = field(default_factory=list)  # per scene: a chunk of a long shot, not a cut
    axes: dict[str, Funscript] = field(default_factory=dict)  # the other axes of a multi-axis script, shown only

    def scene_list(self) -> list[tuple[float, int, bool]]:
        return [(s, k, k in self.flipped) for k, s in enumerate(self.starts)]

    def split(self, threshold: float) -> None:
        """Split the scenes at `threshold`. Flips stay in the script, but the scene numbers change, so they are no
        longer marked."""
        assert self.diffs is not None  # the page only offers it when the differences were kept
        scenes = split_scenes(self.diffs, threshold)
        self.threshold = threshold
        self.starts, self.ends = [sc.start_ms for sc in scenes], [sc.end_ms for sc in scenes]
        self.continued = [sc.continued for sc in scenes]
        self.flipped = set()


def preview_summary(job: PreviewJob) -> str:
    """How many scenes were found at the current threshold, and how many there would be a step either way."""
    cuts = sum(1 for c in job.continued[1:] if not c)
    lines = [t("web.pv.summary", threshold=format(job.threshold, "g"), scenes=len(job.starts), cuts=cuts,
               continued=len(job.starts) - 1 - cuts)]
    if job.diffs is not None:
        lo, hi = max(5.0, round(job.threshold * 0.8)), round(job.threshold * 1.25)
        lines.append(t("web.pv.summary_steps", lo=format(lo, "g"), n_lo=len(split_scenes(job.diffs, lo)),
                       hi=format(hi, "g"), n_hi=len(split_scenes(job.diffs, hi))))
    if job.axes:
        lines.append(t("web.pv.axes_loaded", n=len(job.axes), axes=t("sep.list").join(job.axes)))
    return "".join(lines)


def mirror_span(script: Funscript, t0: float, t1: float, lo: int, hi: int) -> Funscript:
    """The script with the positions of actions in t0 <= at < t1 mirrored within lo..hi."""
    from funscript_gen.export.funscript import Action

    acts = [Action(a.at, lo + hi - a.pos) if t0 <= a.at < t1 else a for a in script.actions]
    return Funscript(acts, script.inverted, script.range, dict(script.metadata)).normalized()


def _paths(value) -> list[Path]:
    """A gr.File value as a list: one path, several (file_count="multiple") or none."""
    if not value:
        return []
    return [Path(value)] if isinstance(value, (str, Path)) else [Path(v) for v in value]


def pair_files(files: list[Path]) -> tuple[Path | None, list[Path]]:
    """The video and the scripts among files picked together: the main script first (the one named like the video is
    preferred), then its axis files."""
    videos = [p for p in files if not is_script(p)]
    video = videos[0] if videos else None
    main, axes, _ = pick_scripts([p for p in files if is_script(p)], video)
    return video, [main, *axes] if main else []


def preview_video_uploaded(picked):
    """預覽 tab: the video box takes several files, so a video and its script (and the axis files of a multi-axis
    script) picked together (the browser does not say which folder a file came from) go to their own boxes. A video
    alone stays as it is."""
    files = _paths(picked)
    if len(files) <= 1 and not any(is_script(p) for p in files):
        return gr.update(), gr.update(), gr.update()
    video, scripts = pair_files(files)
    if video and scripts:
        msg = t("web.pv.picked_both", video=video.name, script=scripts[0].name)
    elif scripts:
        msg = t("web.pv.picked_script", script=scripts[0].name)
    else:
        msg = t("web.pv.picked_one", video=video.name)
    if len(scripts) > 1:
        msg += t("sep.note") + t("web.pv.picked_axes", n=len(scripts) - 1)
    return (gr.update(value=[str(video)] if video else None),
            gr.update(value=[str(f) for f in scripts]) if scripts else gr.update(), msg)


_pv_cancel = threading.Event()  # set by the 取消載入 button; the loading preview stops at its next frame


def preview_cancel() -> str:
    _pv_cancel.set()
    return t("web.pv.cancel_requested", time=time.strftime('%H:%M:%S'))


def local_scripts(text: str | None) -> list[Path]:
    """The 預覽 tab's box of axis files: one funscript per line."""
    lines = [clean_path(line) for line in (text or "").splitlines() if clean_path(line)]
    if lines and not LOCAL_FILES:
        raise gr.Error(t("web.err.no_local_paths"))
    out = []
    for line in lines:
        script = Path(line).expanduser()
        if not script.is_file():
            raise gr.Error(t("web.err.script_not_found", script=script))
        out.append(script)
    return out


def main_and_axes(files: list[Path]) -> tuple[Path, list[Path]]:
    """The scripts of the 預覽 tab: the main script (a file whose name names no axis; a single file is the main one
    whatever its name) and the axis files."""
    mains = [f for f in files if multiaxis.split_name(f)[1] is None]
    if mains:
        return mains[0], [f for f in files if f not in mains]
    if len(files) == 1:
        return files[0], []
    raise gr.Error(t("web.err.need_main_script"))


# --- 工具 tab: merge the axis files of a multi-axis script into one file, or split such a file ----------------------

# Column ids (English, stable); the headers shown are web.tcol.* in the language pack.
TOOL_COLUMNS = ["script", "axis", "name", "actions", "length (s)"]


def tool_headers() -> list[str]:
    return column_headers(TOOL_COLUMNS, "web.tcol")


def tool_paths(files) -> list[Path]:
    """The files of the 工具 tab: the lines of its path box (the desktop app), or the uploads."""
    if LOCAL_FILES:
        return [Path(clean_path(line)).expanduser() for line in (files or "").splitlines() if clean_path(line)]
    return _paths(files)


def tool_rows(plan: multiaxis.Plan) -> list[list]:
    """The tools table: one row per axis of every script in the plan."""
    rows = []
    for s in plan.sets:
        for axis, actions in [(multiaxis.MAIN_AXIS, s.actions), *s.ordered()]:
            last = max((a["at"] for a in actions if isinstance(a, dict) and isinstance(a.get("at"), (int, float))),
                       default=0)
            rows.append([s.name, axis, t(f"axis.{axis}"), len(actions), round(last / 1000, 1)])
    return rows


def tool_problem(code: str, name: str) -> str:
    if code == "unreadable":
        file, _, why = name.partition("\t")
        return t("web.tool.problem.unreadable", file=file, why=why)
    return t(f"web.tool.problem.{code}", name=name)


def tool_message(plan: multiaxis.Plan | None, missing: list[Path] | None = None) -> str:
    """What the 工具 tab found in the files, and what can be done with them."""
    lines = []
    if missing:
        lines.append(t("web.err.not_found", names=t("sep.list").join(str(f) for f in missing)))
    if plan is not None:
        if plan.kind == "merge":
            lines.append(t("web.tool.detected_merge", n=len(plan.sets), axes=sum(len(s.axes) for s in plan.sets)))
        elif plan.kind == "split":
            lines.append(t("web.tool.detected_split", n=len(plan.sets), axes=sum(len(s.axes) for s in plan.sets)))
        elif plan.kind == "single":
            lines.append(t("web.tool.detected_single"))
        else:
            lines.append(t("web.tool.detected_none"))
        lines += [tool_problem(code, name) for code, name in plan.problems]
    return "\n\n".join(f"- {line}" if k else line for k, line in enumerate(lines))


def tool_inspect(files):
    """The 工具 tab, when its files change: tell which kind they are, show them in a table and in the viewer, and
    show the button that fits (合併 for the axis files of a script, 分割 for a file with all its axes).
    Returns the plan (kept for the button), message, table, viewer, merge button, split button."""
    paths = tool_paths(files)
    hide = gr.update(visible=False)
    if not paths:
        return None, "", gr.update(value=[], headers=tool_headers()), "", hide, hide
    missing = [f for f in paths if not f.is_file()]
    plan = multiaxis.classify([f for f in paths if f.is_file()])
    viewer = iframe(axes_viewer_html(plan.sets), height=viewer_height(plan.sets)) if plan.sets else ""
    return (plan, tool_message(plan, missing), gr.update(value=tool_rows(plan), headers=tool_headers()), viewer,
            gr.update(visible=plan.kind == "merge"), gr.update(visible=plan.kind == "split"))


def tool_cleared():
    """The 工具 tab, after a merge or split: the files are done with, so the selection is cleared (the written files
    stay listed) and nothing about them is analysed again. Returns the files box and what tool_inspect returns for none."""
    return ("" if LOCAL_FILES else None, *tool_inspect(None))


def tool_where_changed(where: str):
    """The 工具 tab's 輸出方式: the folder to save in is asked for when saving elsewhere, what to do with the
    originals when writing beside them."""
    return gr.update(visible=where == "elsewhere"), gr.update(visible=where == "beside")


def tool_run(plan: multiaxis.Plan | None, where: str = "beside", folder: str = "", keep: str = "backup"):
    """The 工具 tab's 合併 / 分割 button: write the files of the plan. The desktop app writes beside the originals
    (`where` "beside"; an existing file is renamed to name.backup when `keep` is "backup", else replaced) or into a
    folder (an existing file is always kept as a backup); the web server, which has no original place to write to,
    puts them in its output folder to download. Returns the message and the files."""
    if plan is None or plan.kind not in ("merge", "split"):
        raise gr.Error(t("web.tool.nothing"))
    target, backup = None, False
    if LOCAL_FILES:
        if where == "elsewhere":
            if not clean_path(folder):
                raise gr.Error(t("web.tool.need_folder"))
            target, backup = Path(clean_path(folder)).expanduser(), True
        else:
            backup = keep != "overwrite"
    else:
        target = OUTPUT_DIR / time.strftime("%Y%m%d-%H%M%S")
    try:
        written = multiaxis.write_plan(plan, target, backup)
    except (OSError, ValueError) as e:
        raise gr.Error(t("web.tool.write_failed", e=e))
    lines = [t("web.tool.done_" + plan.kind, n=len(written))]
    lines += [f"`{w.path}`" + (t("web.tool.backup_of", backup=w.backup.name) if w.backup else "") for w in written]
    if plan.kind == "merge":
        lines.append(t("web.tool.axes_stay"))
    return "\n\n".join(f"- {line}" if 0 < k <= len(written) else line for k, line in enumerate(lines)), [str(w.path) for w in written]


@dataclass
class Job:
    """產生 tab: what one run keeps, so scenes can be flipped afterwards without analysing again."""
    video: Path
    result: PipelineResult
    opts: PipelineOptions
    out_path: Path
    reference: Funscript | None
    lines: list[str]  # summary lines of the run
    manual: set[int] = field(default_factory=set)  # scene numbers flipped by hand
    edited: bool = False  # actions edited in the player: flips mirror the edited script instead of rebuilding it
    copy_to: Path | None = None  # also written here (beside a local video), kept up to date like out_path
    local: bool = False  # the video was given by its path, not uploaded
    axis_manual: dict[str, Funscript] = field(default_factory=dict)  # axes edited by hand: they replace the derived ones
    revision: int = 0  # counted up at every save of the 編輯 tab (the output changed there)
    shown: int = 0  # the revision the 產生 tab last showed, to show it again when the 編輯 tab saved since

    def scene_list(self) -> list[tuple[float, int, bool]]:
        return [(p.scene.start_ms, p.scene.index, p.flipped) for p in self.result.plans]


def job_axes(job: Job) -> dict[str, Funscript]:
    """The job's other axes: derived from its script, except those edited by hand (also the ones the settings do not
    make)."""
    axes = derive_axes(job.result.funscript, job.result.plans, job.opts)
    if job.axis_manual:
        axes = {a: fs for a in multiaxis.AXIS_IDS[1:]
                if a in axes or a in job.axis_manual if (fs := job.axis_manual.get(a, axes.get(a))) is not None}
    return axes


def save_job(job: Job) -> tuple[list[Path], dict[str, Funscript]]:
    """Write the job's current script and its axes (derived from it, except those edited by hand) to its output (and
    its copy beside the video); returns the files of the output and the axes. A copy beside the video never replaces an axis file funscript-gen
    did not make."""
    script = job.result.funscript
    axes = job_axes(job)
    written = save_both(script, axes, job.out_path)
    if job.copy_to is not None:
        keep = [merged_path(job.copy_to), *(p for p in (axis_path(job.copy_to, a) for a in axes) if not replaceable(p))]  # the merged file has the main file's name: not beside the video
        save_both(script, axes, job.copy_to, skip=keep)
    return written, axes


def job_outputs(job: Job, start_ms: float = 0.0, play: bool = False):
    """(output file, summary, plot, scene table, player) for the job's current script."""
    from funscript_gen.report import plot_result, possibly_inverted, scene_headers, unsure_scenes

    script = job.result.funscript
    written, axes = save_job(job)
    lines = [t("web.run.actions", n=len(script.actions)) + job.lines[0], *job.lines[1:]]
    if axes:
        lines.append(t("web.run.axes_files", axes=t("sep.list").join(axes)))
    if job.axis_manual:
        lines.append(t("web.run.axes_manual", axes=t("sep.list").join(a for a in multiaxis.AXIS_IDS[1:] if a in job.axis_manual)))
    suspects = possibly_inverted(job.result)
    if suspects:
        lines.append(t("web.run.suspects", scenes=', '.join(map(str, suspects))))
    unsure = unsure_scenes(job.result)
    if unsure:
        lines.append(t("web.run.unsure", scenes=', '.join(map(str, unsure))))
    if job.edited:
        lines.append(t("web.run.hand_edited"))
    if job.manual:
        nums = ",".join(map(str, sorted(job.manual)))
        lines.append(t("web.run.manual_flips", list=nums.replace(',', ', '), nums=nums))
    if job.reference is not None:
        from funscript_gen.evaluate import WIGGLE, compare, drop_wiggles

        sc = compare(job.reference, script)
        w = compare(drop_wiggles(job.reference), script)
        lines.append(t("web.run.compare", f1=format(sc.f1, ".2f"), precision=format(sc.precision, ".2f"),
                       recall=format(sc.recall, ".2f"), corr=format(sc.correlation, ".2f"),
                       lag=format(sc.best_lag_ms, "+.0f"), corr_wide=format(sc.correlation_wide, ".2f"),
                       wiggle=format(WIGGLE, ".0f"), f1_clean=format(w.f1, ".2f")))
    fig = plot_result(job.result, job.reference)
    player = preview(job.video, script, job.reference, job.scene_list(), start_ms, play, suspects,
                     scene_regions(job.result.plans), axes=axes, unsure=unsure, manual_axes=set(job.axis_manual),
                     opts=job.opts, auto=True, rest_spans=rest_spans(job.result.plans))
    merged = [str(p) for p in written if p.parent.name == MERGED_DIR]
    job.shown = job.revision
    return ([str(p) for p in written if p.parent.name != MERGED_DIR], "\n\n".join(lines), fig,
            gr.update(value=job_scene_rows(job), headers=scene_headers()), player, merged or None)


def job_scene_rows(job: Job) -> list[list]:
    """The 產生 tab's scene table: the report's rows, where the flip column shows only whether the scene is flipped
    (flipping is done in the 編輯 tab)."""
    from funscript_gen.report import FLIP_COLUMN, SCENE_COLUMNS, flip_label, scene_rows

    col = SCENE_COLUMNS.index(FLIP_COLUMN)
    rows = scene_rows(job.result)
    for row, plan in zip(rows, job.result.plans):
        if plan.signal is not None and len(plan.signal.actions) and not plan.flipped:
            row[col] = ""
        else:
            row[col] = flip_label(plan)
    return rows


# The columns of a scene's row in the report that the player's scene panel shows (the rest is in the player itself).
SCENE_INFO_COLUMNS = ("mode", "direction", "axis", "roi", "body parts", "actions", "rotation", "note")  # the first two always show


def job_scene_info(job: Job) -> dict[int, dict[str, str]]:
    """Per scene number, the report's row of the scene as label -> text for the player's scene panel (empty and "-"
    values left out)."""
    from funscript_gen.report import SCENE_COLUMNS, scene_headers, scene_rows

    heads = dict(zip(SCENE_COLUMNS, scene_headers()))
    info = {}
    for row, plan in zip(scene_rows(job.result), job.result.plans):
        cells = dict(zip(SCENE_COLUMNS, row))
        info[plan.scene.index] = {heads[c]: str(cells[c]) for c in SCENE_INFO_COLUMNS if str(cells[c]) not in ("", "-")}
    return info


# --- 編輯 tab ------------------------------------------------------------------------------------------------------

@dataclass
class EditSession:
    """What the 編輯 tab works on: a Job (the 產生 tab's run, the same object, so a new run there carries its flips on)
    or a PreviewJob (files loaded in the tab), with one interface for the player and the handlers. `rebuild` tells
    after `apply` whether the player has to be made again to show the saved result (a job's derived axes follow its
    script); a save that changes nothing else is only marked as saved in the player (markSaved)."""
    job: Job | PreviewJob
    rebuild: bool = False

    @property
    def source(self) -> str:
        return "gen" if isinstance(self.job, Job) else "files"

    @property
    def video(self) -> Path:
        return self.job.video

    @property
    def script(self) -> Funscript:
        return self.job.result.funscript if isinstance(self.job, Job) else self.job.script

    @property
    def axes(self) -> dict[str, Funscript]:
        return job_axes(self.job) if isinstance(self.job, Job) else self.job.axes

    @property
    def reference(self) -> Funscript | None:
        return self.job.reference

    @property
    def can_rescene(self) -> bool:
        return isinstance(self.job, PreviewJob) and self.job.diffs is not None

    @property
    def script_name(self) -> str:
        return self.job.out_path.name if isinstance(self.job, Job) else f"{self.job.name}.funscript"

    @property
    def flip_range(self) -> tuple[int, int]:
        """The positions a flipped scene is mirrored within: the settings' range for a job, the loaded script's own
        lowest and highest (fixed at load, so a flip undoes exactly) for files."""
        if isinstance(self.job, Job):
            sig = self.job.opts.signal
            return int(sig.pos_low), int(sig.pos_high)
        return self.job.lo, self.job.hi

    def scene_list(self) -> list[tuple[float, int, bool]]:
        return self.job.scene_list()

    def scene_info(self) -> dict[int, dict[str, str]]:
        """Per scene number, what the player's scene panel tells about it (label -> text)."""
        if isinstance(self.job, Job):
            return job_scene_info(self.job)
        job = self.job
        assert isinstance(job, PreviewJob)
        info = {}
        for k, (t0, t1) in enumerate(zip(job.starts, job.ends)):
            n = sum(1 for a in job.script.actions if t0 <= a.at < t1)
            strength = cut_strength(job.diffs, t0) if job.diffs is not None else None
            if k == 0:
                note = ""
            elif k < len(job.continued) and job.continued[k]:
                note = t("web.pv.note_chunk")
            elif strength is not None and strength < job.threshold * 1.25:
                note = t("web.pv.note_cut")
            else:
                note = ""
            rows = {t("web.pcol.actions"): str(n),
                    t("web.pcol.cut_strength"): "" if strength is None or k == 0 else format(strength, ".1f"),
                    t("web.pcol.note"): note}
            info[k] = {label: text for label, text in rows.items() if text}
        return info

    def apply(self, edits: str | AxisEdits | None) -> int | None:
        """Take what the player edited (its getEdits) into the job: how many things changed, None when nothing did.
        Nothing is written; see `write`."""
        ed = edits if isinstance(edits, AxisEdits) else parse_axis_edits(edits)
        if not ed:
            return None
        if isinstance(self.job, Job):
            n = apply_edits(self.job, ed)
            self.rebuild = bool(ed.flips or ed.main is not None or ed.relink)
        else:
            n = _apply_preview_edits(self.job, ed)
            self.rebuild = False
        return n

    def flip(self, k: int) -> None:
        """Flip scene `k` as a whole, as the player's 反轉此鏡頭 does (the scene's start to the next one's)."""
        if isinstance(self.job, Job):
            flip_job_scene(self.job, k)
        else:
            job = self.job
            assert isinstance(job, PreviewJob)
            end = job.ends[k] if k < len(job.ends) else float("inf")
            job.script = mirror_span(job.script, job.starts[k], end, job.lo, job.hi)  # the other axes stay as they are
            job.flipped ^= {k}

    def write(self) -> tuple[list[str], list[str] | None]:
        """Write the script and its axes (with axes, the file holding all of them too) to the output: (the main file and
        the axis files, the merged file or None)."""
        if isinstance(self.job, Job):
            written, _ = save_job(self.job)
            self.job.revision += 1
        else:
            written = save_both(self.job.script, self.job.axes, _preview_out(self.job))
        merged = [str(p) for p in written if p.parent.name == MERGED_DIR]
        return [str(p) for p in written if p.parent.name != MERGED_DIR], merged or None

    def player(self, t_ms: float = 0.0, play: bool = False) -> str:
        """The 編輯 tab's player (editable), resuming at `t_ms`."""
        job = self.job
        if isinstance(job, Job):
            from funscript_gen.report import possibly_inverted, unsure_scenes

            return preview(job.video, self.script, job.reference, job.scene_list(), t_ms, play,
                           possibly_inverted(job.result), scene_regions(job.result.plans), axes=self.axes,
                           unsure=unsure_scenes(job.result), manual_axes=set(job.axis_manual), opts=job.opts,
                           auto=True, editable=True, scene_info=self.scene_info(), flip_range=self.flip_range,
                           rest_spans=rest_spans(job.result.plans))
        assert isinstance(job, PreviewJob)
        return preview(job.video, job.script, job.reference, job.scene_list(), t_ms, play, axes=job.axes,
                       editable=True, scene_info=self.scene_info(), flip_range=self.flip_range,
                       can_rescene=self.can_rescene)


def _scene_plan(job: Job, number: int):
    plan = next((p for p in job.result.plans if p.scene.index == number), None)
    if plan is None or plan.signal is None or not len(plan.signal.actions):
        raise gr.Error(t("web.err.scene_empty", number=number))
    return plan


def _note_flips(script: Funscript, job: Job) -> None:
    """The flipped scenes in the notes of the metadata, as the pipeline writes them."""
    if "notes" in script.metadata:
        script.metadata["notes"] = re.sub(r"flipped=\[[^\]]*\]", f"flipped={flipped_scenes(job.result.plans)}",
                                          script.metadata["notes"])


def flip_job_scene(job: Job, number: int) -> None:
    """Flip one scene (by its number) of the job's script, within the settings' range. Without hand edits the script
    is built again from the scenes; with them it is mirrored, since building it again would drop the edits."""
    plan = _scene_plan(job, number)
    toggle_flip(plan)
    job.manual ^= {number}
    if job.edited:
        sig = job.opts.signal
        script = mirror_span(job.result.funscript, plan.scene.start_ms, plan.scene.end_ms, sig.pos_low, sig.pos_high)
        _note_flips(script, job)
        job.result.funscript = script
    else:
        refinalize(job.result, job.opts)


def apply_edits(job: Job, edits: str | AxisEdits | None) -> int | None:
    """Take the edits of the 編輯 tab's player into the job: the main axis, the manual axes and the scenes flipped;
    how many things were edited, or None when nothing changed. An axis edited by hand stays as it is when the script
    changes (the derived axes follow it); one given back (`relink`) is derived again.

    A flip is mirrored in the player's main axis. When the script has no hand edits, before or in this save, the flips
    are made on the job as `flip_job_scene` does (the script built again from the scenes, which is what a flip of the
    unedited script has always been) and the player's main axis is not used; otherwise the player's main axis is the
    script, flips included."""
    ed = edits if isinstance(edits, AxisEdits) else parse_axis_edits(edits)
    if not ed:
        return None
    plans = {k: _scene_plan(job, k) for k in sorted(ed.flips)}  # before anything changes: a scene without actions fails
    hand = ed.main is not None and (ed.main_hand or job.edited or not ed.flips)
    for k, plan in plans.items():
        toggle_flip(plan)
        job.manual ^= {k}
    if hand and ed.main is not None:
        script = hand_edited(job.result.funscript, ed.main)
        _note_flips(script, job)
        job.result.funscript = script
        job.edited = True
    elif plans and job.edited:  # hand edits saved before: mirror them (the player sent no change of the main axis)
        sig = job.opts.signal
        script = job.result.funscript
        for plan in plans.values():
            script = mirror_span(script, plan.scene.start_ms, plan.scene.end_ms, sig.pos_low, sig.pos_high)
        _note_flips(script, job)
        job.result.funscript = script
    elif plans:
        refinalize(job.result, job.opts)
    for axis, acts in ed.axes.items():
        if axis != multiaxis.MAIN_AXIS:
            job.axis_manual[axis] = hand_edited(job.result.funscript, simplify(acts))
    for axis in ed.relink:
        job.axis_manual.pop(axis, None)
    return ed.count() - (len(ed.main) if ed.main is not None and not hand else 0)  # the main axis not used is not counted


def _apply_preview_edits(job: PreviewJob, ed: AxisEdits) -> int | None:
    """The same for files: the player's main axis is the script (flips included); the flips only mark the scenes."""
    if ed.main is not None:
        job.script = hand_edited(job.script, ed.main)
    for axis, acts in ed.axes.items():
        if axis != multiaxis.MAIN_AXIS:
            job.axes[axis] = hand_edited(job.axes.get(axis, job.script), simplify(acts))
    job.flipped ^= ed.flips
    return ed.count() - (len(ed.main) if ed.main is not None and ed.flips and not ed.main_hand else 0)  # a flip's mirror is one change


def _preview_out(job: PreviewJob) -> Path:
    if job.out_path is None:
        out_dir = OUTPUT_DIR / time.strftime("%Y%m%d-%H%M%S")
        out_dir.mkdir(parents=True, exist_ok=True)
        job.out_path = out_dir / f"{job.name}.funscript"
    return job.out_path


# What a handler of the 編輯 tab gives back, in the order of the page's components (webui_layout.build): the player
# (a gr.update() leaves it as it is), the session, the two file boxes, the message, the line naming the source, the row
# of file boxes, the row of the sensitivity slider and its button, the "load files" accordion and the slider.
EDIT_VIEW = ("player", "session", "out", "merged", "msg", "head", "files", "rescene", "load", "threshold")


def edit_head(session: EditSession | None) -> str:
    if session is None:
        return t("web.edit.empty")
    return t("web.edit.source", video=session.video.name, script=session.script_name,
             source=t("web.edit.from_" + session.source))


def edit_view(session: EditSession | None, msg: str = "", t_ms: float = 0.0, play: bool = False, **changes) -> tuple:
    """The values of EDIT_VIEW for `session` shown anew: its player at `t_ms`, its source, the row of the sensitivity
    slider only when its scenes can be split again. `changes` replace values by their name in EDIT_VIEW."""
    if session is None:
        values = dict(player="", session=None, out=None, merged=None, msg=msg, head=edit_head(None),
                      files=gr.update(visible=False), rescene=gr.update(visible=False), load=gr.update(open=True),
                      threshold=gr.update())
    else:
        values = dict(player=session.player(t_ms, play), session=session, out=gr.update(), merged=gr.update(),
                      msg=msg, head=edit_head(session), files=gr.update(visible=True),
                      rescene=gr.update(visible=session.can_rescene), load=gr.update(open=False),
                      threshold=gr.update(value=session.job.threshold)
                      if session.can_rescene and isinstance(session.job, PreviewJob) else gr.update())
    values.update(changes)
    return tuple(values[k] for k in EDIT_VIEW)


def edit_same(**changes) -> tuple:
    """The values of EDIT_VIEW that leave everything as it is, but for `changes`."""
    values = {k: gr.update() for k in EDIT_VIEW} | changes
    return tuple(values[k] for k in EDIT_VIEW)


def edit_autosave(session: EditSession | None, t_ms: float = -1.0, play: bool = False, edits: str = ""):
    """Before the tab's source changes: write what is edited and not saved yet. Returns (output files, merged file,
    message); nothing is changed when there is nothing to save."""
    n = session.apply(edits) if session is not None else None
    if session is None or n is None:
        return gr.update(), gr.update(), gr.update()
    out, merged = session.write()
    return out, merged, t("web.edit.autosaved", n=n)


def edit_save(session: EditSession | None, t_ms: float = 0.0, play: bool = False, edits: str = ""):
    """編輯 tab: write what was edited in the player (points, axes and flipped scenes). The player is made again only
    where the result differs from what it shows (a job's derived axes), otherwise it is just marked as saved."""
    if session is None:
        raise gr.Error(t("web.err.load_edit_first"))
    n = session.apply(edits)
    if n is None:
        return edit_same(msg=t("web.msg.no_edits"))
    out, merged = session.write()
    changes = {"player": session.player(max(0.0, t_ms), play)} if session.rebuild else {}
    return edit_same(session=session, out=out, merged=merged, msg=t("web.edit.saved", n=n),
                     head=edit_head(session), **changes)


def edit_from_job(job: Job | None, session: EditSession | None, t_ms: float = 0.0, play: bool = False,
                  edits: str = ""):
    """The 產生 tab's 編輯 button (and the 批次 tab's 開啟): the job is edited in the 編輯 tab. What is edited there and
    not saved yet is written first. Returns EDIT_VIEW and the tabs, which show the 編輯 tab."""
    if job is None:
        raise gr.Error(t("web.err.generate_first"))
    saved = ""
    if session is not None:
        n = session.apply(edits)
        if n is not None:
            session.write()
            saved = t("web.edit.autosaved", n=n)
    new = EditSession(job)
    msg = (saved + t("sep.note") if saved else "") + t("web.edit.opened", name=job.video.name)
    return (*edit_view(new, msg), gr.Tabs(selected="edit"))


def open_batch_job(jobs: dict | None, label: str | None, session: EditSession | None = None, t_ms: float = 0.0,
                   play: bool = False, edits: str = ""):
    """批次: one finished video is edited in the 編輯 tab, where it can be checked, flipped and edited like a run of
    its own."""
    job = (jobs or {}).get(label or "")
    if job is None:
        raise gr.Error(t("web.err.pick_job"))
    return edit_from_job(job, session, t_ms, play, edits)


def gen_refresh(job: Job | None):
    """The 產生 tab is shown again: when the 編輯 tab saved since it last showed the job, its result is shown anew
    (file boxes, summary, plot, scene table, player, merged file)."""
    if job is None or job.shown == job.revision:
        return (gr.update(),) * 6
    return job_outputs(job)


def edit_load(video_path, script_file, reference_file, use_reference=False, scene_threshold=30.0, axes_files=None,
              detect_scenes=True, progress=gr.Progress()):
    """編輯 tab: load a video and a funscript (with the other axes of a multi-axis script and, as a gray line, a
    reference); the scenes are detected unless `detect_scenes` is off (the whole video is then one scene)."""
    if LOCAL_FILES:  # the boxes hold paths
        video_path, script_file = local_video(video_path), local_script(script_file)
        reference_file = local_script(reference_file) if use_reference else None
        axes_files = local_scripts(axes_files)
    video_path = next(iter(_paths(video_path)), None)  # the video box takes several files
    if not video_path:
        raise gr.Error(t("web.err.need_video"))
    scripts = [*_paths(script_file), *_paths(axes_files)]  # the script box takes the axis files of a script too
    if not scripts:
        raise gr.Error(t("web.err.need_script"))
    script_file, axis_files = main_and_axes(scripts)
    try:
        script = Funscript.load(script_file)
        axes = multiaxis.load_separate(script_file, axis_files).funscripts()[1]
        reference = Funscript.load(reference_file) if use_reference and reference_file else None
    except Exception as e:  # noqa: BLE001
        raise gr.Error(t("web.err.script_unreadable", e=e))
    video = Path(video_path)
    _pv_cancel.clear()
    diffs = None
    try:
        duration = max(probe(video).duration_ms, 1.0)
        if detect_scenes:
            shown = [-1]

            def on_frame(ms: float) -> None:
                if _pv_cancel.is_set():
                    raise Cancelled
                pct = int(min(1.0, ms / duration) * 100)
                if pct != shown[0]:  # one update per percent: the bar and the number then move together
                    shown[0] = pct
                    progress(pct / 100, desc=t("web.progress.detect_scenes"))

            diffs = frame_diffs(video, on_frame=on_frame)
    except Cancelled:
        return edit_same(msg=t("web.pv.cancelled"))
    except Exception as e:  # noqa: BLE001
        raise gr.Error(t("web.err.video_unreadable", e=e))
    pos = [a.pos for a in script.actions] or [0, 100]
    job = PreviewJob(video, script, reference, [], [], min(pos), max(pos), output_stem(Path(script_file).stem),
                     diffs=diffs, axes=axes)
    if diffs is not None:
        job.split(float(scene_threshold))
    else:  # no scene detection: the whole video is one scene
        job.starts, job.ends, job.continued = [0.0], [duration], [False]
    return edit_view(EditSession(job), preview_summary(job))


def edit_rescene(session: EditSession | None, threshold: float, t_ms: float, play: bool, edits: str = ""):
    """編輯 tab: split the scenes again at another threshold (no decoding). Unsaved edits are saved first, since the
    player is made again."""
    if session is None:
        return edit_same(msg=t("web.pv.load_first_hint"))
    if not session.can_rescene:
        return edit_same(msg=t("web.pv.no_scenes_hint"))
    job = session.job
    assert isinstance(job, PreviewJob)  # can_rescene is only true for loaded files
    saved = session.apply(edits) is not None
    job.split(float(threshold))
    msg = preview_summary(job) + (t("web.pv.saved_first") if saved else "")
    out, merged = session.write() if saved or job.out_path else (gr.update(), gr.update())  # the same files again
    return edit_view(session, msg, max(0.0, t_ms), play, out=out, merged=merged)


def check_connection(base_url=None, api_key="", model="", bbox_format="", concurrency=None, backend=None,
                     num_ctx=None) -> str:
    from funscript_gen.config import list_models

    s = (_settings_from_form(base_url, api_key, model, bbox_format, concurrency, backend, num_ctx) if base_url
         else current_settings())
    try:
        t0 = time.monotonic()
        models = list_models(s)
        ms = (time.monotonic() - t0) * 1000
    except Exception as e:  # noqa: BLE001 - shown to the user verbatim
        return t("web.conn.failed", url=s.vllm_base_url, e=e)
    mark = "✅" if s.vllm_model in models else t("web.conn.model_missing")
    return t("web.conn.result", mark=mark, url=s.vllm_base_url, ms=format(ms, ".0f"), models=', '.join(models))


# Set by the 取消 button; the running job stops at its next progress report (the AI step reports one per call).
_cancel = threading.Event()


class Cancelled(Exception):
    pass


def cancel_run() -> str:
    _cancel.set()
    return t("web.cancel_requested", time=time.strftime('%H:%M:%S'))


def progress_steps(opts: PipelineOptions, duration_ms: float):
    """generate()'s progress (phase, t_ms) -> (fraction of the whole job, step name)."""
    phases = {"scenes": (0.0, 0.25, t("web.step.scenes")), "ai": (0.25, 0.35, t("web.step.ai")),
              "signal": (0.35, 1.0, t("web.step.signal"))}
    if opts.part_sign:
        phases.update(signal=(0.35, 0.7, t("web.step.signal")), parts=(0.7, 1.0, t("web.step.parts")))

    def step(phase: str, t_ms: float) -> tuple[float, str]:
        lo, hi, label = phases[phase]
        frac = min(1.0, t_ms if phase in ("ai", "parts") else t_ms / max(duration_ms, 1.0))
        return lo + (hi - lo) * frac, label
    return step


def run_lines(result: PipelineResult, elapsed: float, reused: bool = False) -> list[str]:
    """The summary lines of a finished run (Job.lines)."""
    lines = [t("web.run.scenes", n=len(result.plans), elapsed=format(elapsed, ".0f"))
             + (t("web.run.reused") if reused else "")]
    skipped = [p for p in result.plans if p.skip]
    if skipped:
        lines.append(t("web.run.skipped", n=len(skipped)))
    if result.ai_notice:
        lines.append("⚠️ " + result.ai_notice)
    errors = [p for p in result.plans if p.error]
    if errors:
        lines.append(t("web.run.ai_errors", n=len(errors)))
    used = [t("web.run.dev_flow", device=result.flow_device)] if result.flow_device else []
    if result.part_device:
        used.append(t("web.run.dev_parts", device=result.part_device.removesuffix('ExecutionProvider')))
    if used:
        lines.append(t("web.run.devices", list=t("sep.list").join(used)))
    return lines


FORM_NAMES = [o.name for o in UI_OPTIONS]


def run(video_path, local_path, reference_file, previous, *values, progress=None):
    """產生: the form's settings come in FORM_NAMES order (see the signature set below, which Gradio reads). A path in
    `local_path` (the video box of the desktop app, where there is no upload) is used instead of `video_path`.

    `previous` is the last job of this page: when it analysed the same video with the same analysis settings and
    AI backend, only the output is made again from its analysis (render), which takes about a second."""
    if progress is None:  # from Gradio: its progress tracker comes last
        *values, progress = values
    form = dict(zip(FORM_NAMES, values))
    local = local_video(local_path)
    if LOCAL_FILES and form["use_reference"]:  # the reference is a path too: check it before the long part
        reference_file = local_script(reference_file)
    if not video_path and local is None:
        raise gr.Error(t("web.err.need_video_local" if LOCAL_FILES else "web.err.need_video"))
    try:
        settings = resolve(form)
        opts = build_options(settings, ai_settings=current_settings())
        check_devices(opts)
    except (OptionError, DeviceError) as e:
        raise gr.Error(e.local)
    video = local or Path(video_path)
    analysis = previous.result.analysis if isinstance(previous, Job) else None
    if analysis is not None and (previous.opts.ai_settings != opts.ai_settings
                                 or not analysis.serves(video, analysis_key(settings), roll=opts.roll)):
        analysis = None
    try:
        duration = max(probe(video).duration_ms, 1.0)
    except Exception as e:  # noqa: BLE001
        raise gr.Error(t("web.err.video_unreadable", e=e))

    step = progress_steps(opts, duration)

    def on_progress(phase: str, t_ms: float) -> None:
        if _cancel.is_set():
            raise Cancelled
        frac, label = step(phase, t_ms)
        progress(frac, desc=label)

    t0 = time.monotonic()
    _cancel.clear()
    kept: set[int] = set()  # scenes of the new script flipped by hand before and still flipped
    try:
        if analysis is not None:
            progress(0.5, desc=t("web.progress.reuse"))
            # the same scenes: the flips made by hand go on top of the ones the settings ask for
            kept = set(previous.manual)
            result = render(analysis, replace(opts, flip_scenes=tuple(sorted(set(opts.flip_scenes) ^ kept))))
        else:
            result = generate(video, opts, progress=on_progress)
            old = previous.result.analysis if isinstance(previous, Job) and previous.manual else None
            if old is not None and old.same_video(video):  # the same file's content, wherever it lies now
                kept = set(carry_flips(previous.result, previous.manual, result))
                for plan in result.plans:
                    if plan.scene.index in kept:
                        toggle_flip(plan)
                if kept:
                    refinalize(result, opts)
    except Cancelled:
        raise gr.Error(t("web.err.cancelled"))
    except DeviceError as e:  # a GPU that the check found but that did not load
        raise gr.Error(e.local)
    except Exception as e:  # noqa: BLE001
        raise gr.Error(t("web.err.failed", e=e))
    elapsed = time.monotonic() - t0

    stem = output_stem(video.stem)
    out_dir = OUTPUT_DIR / time.strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{stem}.funscript"
    save_both(result.funscript, derive_axes(result.funscript, result.plans, opts), out_path)
    output_store().purge_expired()  # never removes out_dir: it was just written

    reference = None
    lines = run_lines(result, elapsed, analysis is not None)
    if form["use_reference"] and reference_file:
        try:
            reference = Funscript.load(reference_file)
        except Exception as e:  # noqa: BLE001
            lines.append(t("web.run.ref_unreadable", e=e))

    copy_to = beside_copy(video, lines) if local is not None else None
    if kept:
        lines.append(t("web.run.flips_kept", list=", ".join(map(str, sorted(kept)))))
    job = Job(video, result, opts, out_path, reference, lines, manual=kept, copy_to=copy_to, local=local is not None)
    # the axes edited by hand belong to the video, not to the settings: they go on to the new run (the main axis'
    # edited points cannot, they sit on the positions of the settings that made them)
    if isinstance(previous, Job) and previous.axis_manual and (
            analysis is not None or previous.result.analysis.same_video(video)):
        job.axis_manual = dict(previous.axis_manual)
        lines.append(t("web.run.axes_carried", axes=t("sep.list").join(
            a for a in multiaxis.AXIS_IDS[1:] if a in job.axis_manual)))
    return (*job_outputs(job), job, gr.update())


run.__signature__ = inspect.Signature(  # type: ignore[attr-defined]  # Gradio reads the parameters from it
    [inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD)
     for n in ("video_path", "local_path", "reference_file", "previous", *FORM_NAMES)]
    + [inspect.Parameter("progress", inspect.Parameter.POSITIONAL_OR_KEYWORD, default=gr.Progress())])


BATCH_STATUS = ("pending", "done", "failed", "cancelled", "skipped")  # their names are web.batch.status.*


def batch_columns() -> list[str]:
    return [t(f"web.batch.col_{k}") for k in ("num", "video", "status", "scenes", "actions", "inverted", "seconds", "error")]


def batch_status_name(status: str) -> str:
    return t(f"web.batch.status.{status}")


def batch_label(k: int, item) -> str:
    return f"{k + 1}. {item.video.name}"


def batch_rows(items: list) -> list[list]:
    from funscript_gen.report import possibly_inverted

    rows = []
    for k, item in enumerate(items):
        res = item.result
        rows.append([k + 1, item.video.name, batch_status_name(item.status),
                     len(res.plans) if res else "", len(res.funscript.actions) if res else "",
                     ", ".join(map(str, possibly_inverted(res))) if res else "",
                     f"{item.seconds:.0f}" if item.status in ("done", "failed") else "", item.error])
    return rows


def batch_summary(items: list, out_dir: Path) -> str:
    counts = {s: sum(i.status == s for i in items) for s in BATCH_STATUS}
    done = t("sep.list").join(t("web.batch.count", status=batch_status_name(s), n=n) for s, n in counts.items() if n)
    return t("web.batch.summary", total=len(items), done=done, folder=out_dir.name)


def run_batch_ui(files, local_paths, *values, progress=None):
    """批次: every uploaded video, then every video in `local_paths` (desktop app only: one video or folder per line),
    with the 產生 tab's settings (FORM_NAMES order), one after another, into one output folder. A generator: the table
    fills in as the videos finish. Yields (table, files, merged files, summary, jobs, choices)."""
    from funscript_gen.batch import BatchItem, output_paths, run_batch

    if progress is None:  # from Gradio: its progress tracker comes last
        *values, progress = values
    local = local_videos(local_paths)
    videos = [Path(f) for f in files or []] + local
    if not videos:
        raise gr.Error(t("web.err.need_videos"))
    try:
        settings = resolve(dict(zip(FORM_NAMES, values)))
        opts = build_options(settings, ai_settings=current_settings())
        check_devices(opts)
    except (OptionError, DeviceError) as e:
        raise gr.Error(e.local)
    out_dir = OUTPUT_DIR / time.strftime("%Y%m%d-%H%M%S")
    items = [BatchItem(v, o) for v, o in zip(videos, output_paths(videos, out_dir, output_stem))]
    jobs: dict[str, Job] = {}

    def outputs(note: str = ""):
        sets = [download_files(i.output, opts) for i in items if i.status == "done"]
        files_out = [str(p) for single, _ in sets for p in single]
        merged_out = [str(p) for _, both in sets for p in both]
        return (gr.update(value=batch_rows(items), headers=batch_columns()), files_out or None, merged_out or None,
                note or batch_summary(items, out_dir), jobs, gr.update(choices=list(jobs), value=None))

    _cancel.clear()
    n = len(items)
    for k, item in enumerate(items):
        if _cancel.is_set():
            item.status = "cancelled"
            continue
        try:
            step = progress_steps(opts, probe(item.video).duration_ms)
        except Exception as e:  # noqa: BLE001 - not a readable video: the next one runs
            item.status, item.error = "failed", t("web.err.video_unreadable", e=e)
            yield outputs(t("web.batch.progress", k=k + 1, n=n))
            continue

        def on_progress(_k: int, phase: str, t_ms: float, k=k, step=step, name=item.video.name) -> None:
            if _cancel.is_set():
                raise Cancelled
            frac, label = step(phase, t_ms)
            progress((k + frac) / n, desc=t("web.batch.item_progress", k=k + 1, n=n, name=name, label=label))

        run_batch([item], opts, on_progress=on_progress, stopped=_cancel.is_set, keep_results=True, all_files=True)
        if item.status == "done":
            lines = run_lines(item.result, item.seconds)
            copy_to = beside_copy(item.video, lines) if item.video in local else None
            job = Job(item.video, item.result, opts, item.output, None, lines, copy_to=copy_to,
                      local=item.video in local)
            if copy_to is not None:
                save_job(job)
            jobs[batch_label(k, item)] = job
        if item.status == "failed":
            item.error = t("web.err.failed", e=item.error)
        yield outputs(t("web.batch.progress_done", k=k + 1, n=n) if k + 1 < n and not _cancel.is_set() else "")
    output_store().purge_expired()  # never removes out_dir: it was just written
    yield outputs()


run_batch_ui.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
    [inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD) for n in ("files", "local_paths", *FORM_NAMES)]
    + [inspect.Parameter("progress", inspect.Parameter.POSITIONAL_OR_KEYWORD, default=gr.Progress())])


# Radios with elem_classes "segmented" (Opt.control) drawn as one bar of joined buttons, the chosen one filled.
def create_app(cleanup_file: str | Path | None = None, last_file: str | Path | None = None):
    global _cleanup_file, _last_file
    _cleanup_file = Path(cleanup_file) if cleanup_file else DEFAULT_CLEANUP_FILE
    _last_file = Path(last_file) if last_file else DEFAULT_LAST_FILE
    i18n.init(saved=saved_language())

    import fastapi
    from fastapi.responses import FileResponse

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    demo = build()
    demo.queue(default_concurrency_limit=1)  # one job at a time: pose/flow are CPU-bound

    app = fastapi.FastAPI()

    @app.api_route("/media/{token}", methods=["GET", "HEAD"])
    def media(token: str):
        path = MEDIA.get(token)
        if path is None or not path.is_file():
            raise fastapi.HTTPException(status_code=404)
        return FileResponse(path)  # honours Range requests, so the player can seek

    return gr.mount_gradio_app(app, demo, path="/", allowed_paths=[str(OUTPUT_DIR)], css=SEGMENTED_CSS + UI_CSS,
                               theme=THEME, footer_links=[],  # no "Use via API / Built with Gradio / Settings" links
                               js=UI_JS if LOCAL_FILES else None)


def make_server(host: str = "127.0.0.1", port: int = 7860, cleanup_file: str | Path | None = None,
                last_file: str | Path | None = None):
    """The web UI as a uvicorn server (not started yet); its output cleanup is started."""
    import uvicorn

    class Server(uvicorn.Server):
        async def shutdown(self, sockets=None) -> None:
            # Every open page keeps Gradio's heartbeat stream open, and the graceful shutdown would wait for it
            # until the page is closed or reloaded. Stop listening and drop the connections: the streams then end
            # as if the page had gone, so Ctrl+C stops the server at once.
            for server in self.servers:
                server.close()
            for connection in list(self.server_state.connections):
                connection.transport.close()
            await super().shutdown(sockets)

    app = create_app(cleanup_file, last_file)
    output_store().start_auto_cleanup()
    return Server(uvicorn.Config(app, host=host, port=port, log_level="warning",
                                 timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_S))


def launch(host: str = "127.0.0.1", port: int = 7860, cleanup_file: str | Path | None = None,
           last_file: str | Path | None = None) -> None:
    try:
        make_server(host, port, cleanup_file, last_file).run()
    finally:
        _cancel.set()  # a running job's worker thread is not a daemon and would keep the process alive
        ollama_setup.stop_started()  # the Ollama started by the settings tab's one-click run


# The page itself (components and wiring) is in webui_layout.py; it takes its handlers from this module when built.
from funscript_gen.webui_layout import (  # noqa: E402,F401 - the names stay reachable here (app.py, the tests)
    LANGUAGE_LABEL, OPEN_GROUPS, SEGMENTED_CSS, SETTINGS_TAB_GROUPS, THEME, UI_CSS, UI_JS, build, path_row, settings_form,
)
