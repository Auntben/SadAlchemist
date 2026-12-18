import difflib
import os
import re
import shutil
import subprocess
import sys

from PyQt6.QtCore import Qt, QSize, QProcess, QSettings, QUrl, QRegularExpression, QLocale, QTimer
from PyQt6.QtGui import (
    QBrush, QIcon, QFont, QColor, QPixmap, QPainter, QDesktopServices, QKeySequence,
    QShortcut, QRegularExpressionValidator, QDoubleValidator, QValidator
)
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox,
    QPushButton, QFileDialog, QLabel, QLineEdit, QMessageBox, QComboBox,
    QTreeWidget, QTreeWidgetItem, QPlainTextEdit, QInputDialog, QProgressBar,
    QCheckBox, QHeaderView, QSpinBox, QDialog, QDialogButtonBox, QGridLayout, QScrollArea
)

APP_NAME = "SadAlchemist"
APP_VERSION = "26.2"

IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.exr')
AUDIO_EXTS = ('.wav', '.mp3', '.aac', '.flac', '.m4a', '.ogg',
              '.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v')

# Every preset carries everything needed to build both the filename and the ffmpeg command.
# "codec": "h264" is resolved at render time to h264_nvenc or libx264.
# "even": scale to even dimensions (required by 4:2:0 / 4:2:2 chroma subsampling).
PRORES_AUDIO = ["-c:a", "pcm_s24le"]
PRESETS = [
    {"key": "h264", "label": "H.264 MP4 - Preview 25 Mbps", "ext": "mp4", "codec": "h264",
     "args": ["-b:v", "25M", "-movflags", "+faststart"], "pix_fmt": "yuv420p", "even": True,
     "audio": ["-c:a", "aac", "-b:a", "320k"]},
    {"key": "prores_proxy", "label": "ProRes 422 Proxy", "ext": "mov", "codec": "prores_ks",
     "args": ["-profile:v", "0", "-vendor", "apl0"], "pix_fmt": "yuv422p10le", "even": True,
     "audio": PRORES_AUDIO},
    {"key": "prores_lt", "label": "ProRes 422 LT", "ext": "mov", "codec": "prores_ks",
     "args": ["-profile:v", "1", "-vendor", "apl0"], "pix_fmt": "yuv422p10le", "even": True,
     "audio": PRORES_AUDIO},
    {"key": "prores_422", "label": "ProRes 422", "ext": "mov", "codec": "prores_ks",
     "args": ["-profile:v", "2", "-vendor", "apl0"], "pix_fmt": "yuv422p10le", "even": True,
     "audio": PRORES_AUDIO},
    {"key": "prores_hq", "label": "ProRes 422 HQ", "ext": "mov", "codec": "prores_ks",
     "args": ["-profile:v", "3", "-vendor", "apl0"], "pix_fmt": "yuv422p10le", "even": True,
     "audio": PRORES_AUDIO},
    {"key": "prores_4444", "label": "ProRes 4444 (keeps alpha)", "ext": "mov", "codec": "prores_ks",
     "args": ["-profile:v", "4", "-vendor", "apl0"], "pix_fmt": "yuva444p10le", "even": False,
     "audio": PRORES_AUDIO},
    {"key": "prores_4444xq", "label": "ProRes 4444 XQ (keeps alpha)", "ext": "mov", "codec": "prores_ks",
     "args": ["-profile:v", "5", "-vendor", "apl0"], "pix_fmt": "yuva444p10le", "even": False,
     "audio": PRORES_AUDIO},
]
PRESETS_BY_KEY = {p["key"]: p for p in PRESETS}

FPS_CHOICES = ["23.976", "24", "25", "29.97", "30", "48", "50", "59.94", "60"]
NTSC_RATES = {"23.976": "24000/1001", "29.97": "30000/1001",
              "47.952": "48000/1001", "59.94": "60000/1001"}

HWACCEL_CHOICES = ["Auto-detect", "NVIDIA (h264_nvenc)", "CPU (libx264)"]

# Tree columns
COL_REMOVE, COL_FOLDER, COL_FRAMES, COL_TAKE, COL_VERSION, COL_AUDIO, COL_OUTPUT, COL_STATUS = range(8)

# Extra entries in the audio dropdowns, alongside real file paths
AUDIO_BROWSE = "<browse>"
AUDIO_DISCARD = "<discard>"

SEQ_RE = re.compile(r"^(.*?)(\d+)(\.[^.]+)$")

if sys.platform == "win32":
    CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW
else:
    CREATE_NO_WINDOW = 0


def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    if hasattr(sys, '_MEIPASS'):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)


def find_tool(name):
    """ Look for a bundled binary first, then the dev folders, then common install locations and PATH """
    exe = name + ".exe" if sys.platform == "win32" else name
    candidates = [resource_path(os.path.join("bin", exe))]
    if not hasattr(sys, '_MEIPASS'):
        dev_folder = "ffmpeg_win" if sys.platform == "win32" else "ffmpeg_osx"
        candidates.append(resource_path(os.path.join(dev_folder, exe)))
        candidates.append(resource_path(os.path.join("ffmpeg_bin", exe)))
    if sys.platform == "darwin":
        # GUI apps on macOS don't inherit the shell PATH
        candidates += [os.path.join("/opt/homebrew/bin", exe), os.path.join("/usr/local/bin", exe)]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return shutil.which(name)


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


def parse_fps(text):
    """ Returns (ffmpeg framerate string, float fps), or None if invalid """
    text = text.strip()
    try:
        value = float(text)
    except ValueError:
        return None
    if value <= 0 or value > 1000:
        return None
    if text in NTSC_RATES:
        num, den = NTSC_RATES[text].split("/")
        return NTSC_RATES[text], int(num) / int(den)
    return text, value


def scan_sequence(folder):
    """ Find the image sequence in a folder. Returns (info dict, None) or (None, error message). """
    try:
        names = os.listdir(folder)
    except OSError as e:
        return None, str(e)
    groups = {}
    for name in names:
        if not name.lower().endswith(IMAGE_EXTS):
            continue
        match = SEQ_RE.match(name)
        if match:
            prefix, digits, ext = match.groups()
            groups.setdefault((prefix, ext), []).append(digits)
    if not groups:
        return None, "No numbered image files found."

    # Use the largest sequence if the folder holds more than one
    (prefix, ext), digit_strings = max(groups.items(), key=lambda kv: len(kv[1]))
    frames = sorted(int(d) for d in digit_strings)
    # The smallest width works for padded, unpadded, and padded-then-overflowing numbering
    pad = min(len(d) for d in digit_strings)
    start, end = frames[0], frames[-1]

    # ffmpeg stops reading at the first missing frame
    first_gap = None
    for prev, cur in zip(frames, frames[1:]):
        if cur != prev + 1:
            first_gap = prev + 1
            break
    render_frames = (first_gap - start) if first_gap is not None else len(frames)

    return {
        "pattern": f"{prefix.replace('%', '%%')}%0{pad}d{ext}",
        "ext": ext,
        "start": start,
        "end": end,
        "count": len(frames),
        "missing": (end - start + 1) - len(frames),
        "first_gap": first_gap,
        "render_frames": render_frames,
    }, None


def next_final_version(base_name, existing_names):
    """ Highest existing <base>_Final_v<N>[_suffix].* version plus one """
    rx = re.compile(re.escape(base_name) + r"_Final_v(\d+)(?:_[^.]*)?\.[^.]+$", re.IGNORECASE)
    versions = [int(m.group(1)) for name in existing_names if (m := rx.match(name))]
    return max(versions, default=0) + 1


def norm_path(path):
    return os.path.normcase(os.path.normpath(path))


def clean_name_part(text):
    """ Trim spaces and separators so we don't end up with double underscores """
    return text.strip().strip("_-. ")


def normalize_name(text):
    """ Lowercase, with spaces, dashes and dots treated the same as underscores """
    return re.sub(r"[\s\-._]+", "_", text.lower()).strip("_")


def strip_render_tags(name):
    """ Cut a normalized name at the _tkNN / _final_vN this app adds, leaving prefix + folder name """
    match = re.match(r"(.+)_(?:tk\d+|final_v\d+)(?:_|$)", name)
    return match.group(1) if match else name


def contains_name(needle, haystack):
    """ True if needle appears as whole words, so shot_010 is not found in shot_0100 """
    return bool(needle) and f"_{needle}_" in f"_{haystack}_"


def natural_key(text):
    """ Sort tk2 before tk10 """
    return [(0, int(part), "") if part.isdigit() else (1, 0, part)
            for part in re.findall(r"\d+|\D+", text.lower())]


EPISODE_LABELS = {"e", "ep", "eps", "episode"}
SEQUENCE_LABELS = {"sq": "sq", "seq": "sq", "sequence": "sq", "act": "act"}
SCENE_LABELS = {"sc", "scn", "scene", "sh", "sht", "shot"}
# Finds where one labelled number runs into the next, as in sq01sc004
JOINED_RE = re.compile(r"(\d[a-z]?)(?=(?:e|ep|episode|sq|seq|act|sc|scn|scene|sh|shot)\d)")


def parse_shot(name):
    """ Read project, episode, sequence/act and scene from a name.

    IFS_102_ACT3D_SC009 and if_stanley_could_talk_episode_02_act_3d_sc009_comp_v15 give the same
    sequence and scene, and matching episodes. Numbers are (number, letter), so padding is ignored.
    Returns None if the name has no scene number.
    """
    name = normalize_name(name)
    name = re.sub(r"(?<!\d)(?:20\d{6}(?:_\d{6})?|20\d\d_\d\d_\d\d)(?!\d)", "", name)  # dates
    name = re.split(r"_(?:v|tk|final_v)_?\d+", name)[0]
    tokens = [t for t in JOINED_RE.sub(r"\1_", name).split("_") if t]

    fields, words = [], []  # words: [(token index, text)]
    for i, token in enumerate(tokens):
        match = re.fullmatch(r"([a-z]*)(\d+)([a-z]?)", token)
        if not match:
            words.append((i, token))
            continue
        label, number, letter = match.groups()
        if not label and i and tokens[i - 1].isalpha():
            label = tokens[i - 1]
        elif label:
            words.append((i, label))
        fields.append({"pos": i, "label": label, "value": (int(number), letter)})
    known = EPISODE_LABELS | SCENE_LABELS | set(SEQUENCE_LABELS)

    scene = next((f for f in fields if f["label"] in SCENE_LABELS), None)
    sequence = next((f for f in fields if f["label"] in SEQUENCE_LABELS
                     and (scene is None or f["pos"] < scene["pos"])), None)
    episode = next((f for f in fields if f["label"] in EPISODE_LABELS), None)
    if scene is None and sequence:
        # SQ01_004: an unlabelled number right after the sequence is the scene
        scene = next((f for f in fields if f["pos"] == sequence["pos"] + 1), None)
    elif scene is None and not episode:
        # No labels at all, as in HB_102_001_004: read the longest run of numbers from the right
        runs = []
        for field in fields:
            if runs and runs[-1][-1]["pos"] == field["pos"] - 1:
                runs[-1].append(field)
            else:
                runs.append([field])
        if runs:
            run = max(runs, key=len)
            scene = run[-1]
            sequence = run[-2] if len(run) > 1 else None
    elif scene is None:
        rest = [f for f in fields if f["pos"] > episode["pos"] and f["label"] not in known]
        if len(rest) == 2:
            sequence, scene = rest
    if scene is None:
        return None

    first = sequence or scene
    if sequence is None or episode is None:
        before = [f for f in fields if f["pos"] < first["pos"] and f["label"] not in known]
        if episode is None and before:
            episode = before[-1]
    episode_number = episode["value"][0] if episode else None
    if episode:
        season = next((f for f in fields if f["label"] == "s" and f["pos"] == episode["pos"] - 1), None)
        if season and episode_number < 100:
            episode_number += season["value"][0] * 100  # s01e02 is 102
        first = min(first, episode, key=lambda f: f["pos"])
    project = [word for i, word in words if i <= first["pos"] and word not in known]
    return {
        "project": project,
        "episode": episode_number,
        "sequence": sequence["value"] if sequence else None,
        "sequence_kind": SEQUENCE_LABELS.get(sequence["label"]) if sequence else None,
        "scene": scene["value"],
    }


def same_project(a, b):
    """ True if two lists of project words could be the same project, e.g. HB and The House Band """
    short, long = sorted((a, b), key=lambda words: len("".join(words)))
    short_text, long_text = "".join(short), "".join(long)
    if short_text in long_text:
        return True  # also when a name has no project part
    for i, word in enumerate(long):
        # An abbreviation: its letters appear in order, starting at the start of a word
        letters = iter("".join(long[i:]))
        if word[0] == short_text[0] and all(c in letters for c in short_text):
            return True
    return False


def shot_score(a, b):
    """ How well two parsed names agree. None if they are different shots; higher is better. """
    if not a or not b or a["scene"] != b["scene"]:
        return None
    if a["sequence"] and b["sequence"] and a["sequence"] != b["sequence"]:
        return None
    episode = 0
    if a["episode"] is not None and b["episode"] is not None:
        low, high = sorted((a["episode"], b["episode"]))
        if low == high:
            episode = 2
        elif low < 100 <= high and high % 100 == low:
            episode = 1  # episode_02 and 102
        else:
            return None
    project = same_project(a["project"], b["project"])
    if not project:
        # A differently named project is only trusted when everything else agrees
        if episode != 2 or not a["sequence"] or a["sequence"] != b["sequence"] \
                or a["sequence_kind"] != b["sequence_kind"]:
            return None
    return int(project), episode, int(bool(a["sequence"] and b["sequence"]))


def match_audio(audio_paths, folder_paths, available, prefix=""):
    """ Match audio files to image sequence folders by name.

    Only folders in `available` can be assigned, but all of them are compared, so a file whose real
    folder is already taken doesn't fall through to a worse match.
    Returns ({audio: folder}, {unresolved audio: suggested folder or None}).
    """
    folders = {f: normalize_name(os.path.basename(f)) for f in folder_paths}
    prefix = normalize_name(prefix)
    folder_shots = {f: parse_shot(name) for f, name in folders.items()}
    shots = {}
    stripped_names = {}
    claims = {}  # folder -> [(rank, audio)]
    for audio in audio_paths:
        raw = normalize_name(os.path.splitext(os.path.basename(audio))[0])
        stripped = strip_render_tags(raw)
        if prefix and stripped.startswith(prefix + "_"):
            stripped = stripped[len(prefix) + 1:]
        stripped_names[audio] = stripped
        shots[audio] = parse_shot(raw)
        scores = {f: shot_score(shots[audio], shot) for f, shot in folder_shots.items()}
        best_score = max((score for score in scores.values() if score), default=None)

        # Best kind of match first
        tiers = (
            [f for f, name in folders.items() if name == raw],
            [f for f, name in folders.items() if name == stripped],
            [f for f, name in folders.items() if contains_name(name, raw)],
            [f for f, score in scores.items() if score and score == best_score],
            [f for f, name in folders.items() if len(stripped) >= 3 and contains_name(stripped, name)],
        )
        for rank, hits in enumerate(tiers):
            if not hits:
                continue
            if rank == 2:
                # The most specific folder name wins
                longest = max(len(folders[f]) for f in hits)
                hits = [f for f in hits if len(folders[f]) == longest]
            if len(hits) == 1:
                claims.setdefault(hits[0], []).append((rank, audio))
            break

    mapping, suggestions = {}, {}
    for folder, claimants in claims.items():
        if folder not in available:
            continue
        best = min(rank for rank, _ in claimants)
        winners = [audio for rank, audio in claimants if rank == best]
        if len(winners) == 1:
            mapping[winners[0]] = folder
        else:
            # e.g. several takes of one shot: the user decides, with the highest take suggested
            suggestions[max(winners, key=lambda a: natural_key(os.path.basename(a)))] = folder

    free = [f for f in folder_paths
            if f in available and f not in mapping.values() and f not in suggestions.values()]
    claimed = {audio for claimants in claims.values() for _, audio in claimants}
    unresolved = {}
    for audio in audio_paths:
        if audio in mapping:
            continue
        suggestion = suggestions.get(audio)
        if suggestion is None and audio not in claimed:
            name, shot = stripped_names[audio], shots[audio]
            # Same sequence and scene but another episode or project: likely a typo, so only suggest it
            near = [f for f in free if shot and folder_shots[f] and shot["sequence"]
                    and all(shot[k] == folder_shots[f][k] for k in ("sequence", "sequence_kind", "scene"))]
            if len(near) == 1:
                unresolved[audio] = near[0]
                free.remove(near[0])
                continue
            numbers = [int(n) for n in re.findall(r"\d+", name)]
            scored = [(difflib.SequenceMatcher(None, name, folders[f]).ratio(), f) for f in free
                      # Different numbers means a different shot, however similar the rest is
                      if [int(n) for n in re.findall(r"\d+", folders[f])] == numbers]
            scored = [entry for entry in scored if entry[0] >= 0.6]
            if scored:
                suggestion = max(scored)[1]
                free.remove(suggestion)
        unresolved[audio] = suggestion
    return mapping, unresolved


def display_names(paths):
    """ {path: file name}, with the parent folder added where names repeat """
    names = [os.path.basename(p).lower() for p in paths]
    result = {}
    for path, name in zip(paths, names):
        label = os.path.basename(path)
        if names.count(name) > 1:
            label += f"  ({os.path.basename(os.path.dirname(path))})"
        result[path] = label
    return result


class NumberSpinBox(QSpinBox):
    """ Shows numbers as tk01 or v3 and accepts typing them with or without the letters """

    def __init__(self, tag, digits, maximum, parent=None):
        super().__init__(parent)
        self.tag = tag
        self.digits = digits
        self.setRange(1, maximum)
        self.setPrefix(tag)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def textFromValue(self, value):
        return f"{value:0{self.digits}d}"

    def valueFromText(self, text):
        digits = re.sub(r"\D", "", text)
        return int(digits) if digits else self.value()

    def validate(self, text, pos):
        stripped = re.sub(rf"^{self.tag}", "", text, flags=re.IGNORECASE)
        if stripped == "":
            return QValidator.State.Intermediate, text, pos
        if stripped.isdigit() and int(stripped) <= self.maximum():
            # A leading 0 is fine while typing "05"
            state = QValidator.State.Acceptable if int(stripped) >= 1 else QValidator.State.Intermediate
            return state, text, pos
        return QValidator.State.Invalid, text, pos

    def wheelEvent(self, event):
        # Scrolling the queue must not change values under the cursor
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class RowComboBox(QComboBox):
    """ Combo box for use inside a scrolling list """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)

    def wheelEvent(self, event):
        event.ignore()

    def showPopup(self):
        # Long file names would otherwise be cut off at the column width
        self.view().setMinimumWidth(min(self.view().sizeHintForColumn(0) + 30, 700))
        super().showPopup()


class AudioMapDialog(QDialog):
    """ Lets the user pick a folder for each audio source that couldn't be mapped automatically """

    def __init__(self, suggestions, folders, current_audio, parent=None):
        """ suggestions: {audio: folder or None}; folders: paths; current_audio: {folder: audio} """
        super().__init__(parent)
        self.setWindowTitle("Map Audio Sources")
        self.resize(720, min(180 + 34 * len(suggestions), 600))
        self.combos = {}

        layout = QVBoxLayout(self)
        intro = QLabel("These audio sources aren't mapped to an image sequence. Choose a folder for each one. "
                       "Anything left unassigned stays available in the queue's Audio Source dropdowns.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        folder_labels = display_names(folders)
        audio_labels = display_names(list(suggestions))
        for row, (audio, suggested) in enumerate(suggestions.items()):
            label = QLabel(audio_labels[audio])
            label.setToolTip(audio)
            grid.addWidget(label, row, 0)
            combo = RowComboBox()
            combo.addItem("Leave unassigned", None)
            for folder in folders:
                text = folder_labels[folder]
                if current_audio.get(folder):
                    text += f"  - replaces {os.path.basename(current_audio[folder])}"
                combo.addItem(text, folder)
            combo.addItem("Remove this audio source", AUDIO_DISCARD)
            if suggested:
                combo.setCurrentIndex(max(combo.findData(suggested), 0))
            combo.currentIndexChanged.connect(self._check_duplicates)
            grid.addWidget(combo, row, 1)
            self.combos[audio] = combo
        grid.setRowStretch(len(suggestions), 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(grid_widget)
        layout.addWidget(scroll, stretch=1)

        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: red;")
        layout.addWidget(self.error_label)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._check_duplicates()

    def choices(self):
        return {audio: combo.currentData() for audio, combo in self.combos.items()}

    def _check_duplicates(self, *_):
        chosen = [c for c in self.choices().values() if c and c != AUDIO_DISCARD]
        repeated = sorted({os.path.basename(c) for c in chosen if chosen.count(c) > 1})
        self.error_label.setText(
            f"More than one audio source is mapped to: {', '.join(repeated)}" if repeated else "")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not repeated)


def x_icon():
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setPen(QColor("red"))
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.drawLine(4, 4, 12, 12)
    painter.drawLine(12, 4, 4, 12)
    painter.end()
    return QIcon(pixmap)


def check_icon():
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor("green"))
    painter.drawLine(4, 10, 8, 14)
    painter.drawLine(8, 14, 13, 5)
    painter.end()
    return QIcon(pixmap)


class FFmpegGUI(QWidget):
    _nvenc_ok = None  # Cached NVENC probe result

    def __init__(self):
        super().__init__()
        self.setWindowIcon(QIcon(resource_path("SadAlchemist.ico")))
        self.resize(1050, 860)
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.settings = QSettings("Sadfish", APP_NAME)

        self.process = None
        self.jobs = []
        self.job_index = -1
        self.cancel_requested = False
        self.batch_results = {"done": 0, "failed": 0}
        self.seq_info = {}  # normalized folder path -> scan_sequence info
        self.audio_sources = []  # every audio file added so far, mapped to a row or not
        self._read_buffer = ""

        self.layout = QVBoxLayout()

        # --- Title ---
        self.title_label = QLabel(f"{APP_NAME} v{APP_VERSION}")
        font = QFont()
        font.setPointSize(20)
        font.setBold(True)
        self.title_label.setFont(font)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.layout.addWidget(self.title_label)

        self.subtitle_label = QLabel("Image Sequence to Video Conversion")
        subtitle_font = QFont()
        subtitle_font.setPointSize(12)
        subtitle_font.setItalic(True)
        self.subtitle_label.setFont(subtitle_font)
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.layout.addWidget(self.subtitle_label)

        # --- Render queue ---
        queue_group = QGroupBox("Render Queue")
        queue_layout = QVBoxLayout()
        queue_group.setLayout(queue_layout)

        self.queue_hint = QLabel(
            "Drag & drop image sequence folders and audio sources anywhere on this window. Audio is mapped to "
            "folders by name; use the Audio Source dropdown to change it. Delete removes selected rows.")
        self.queue_hint.setWordWrap(True)
        self.queue_hint.setStyleSheet("color: gray;")
        queue_layout.addWidget(self.queue_hint)

        self.input_tree = QTreeWidget()
        self.input_tree.setColumnCount(8)
        self.input_tree.setHeaderLabels(
            ["", "IMG SQ Folder", "Frames", "Take #", "Version", "Audio Source (optional)", "Output Filename", "Status"])
        self.input_tree.setRootIsDecorated(False)
        self.input_tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.input_tree.setEditTriggers(QTreeWidget.EditTrigger.NoEditTriggers)
        self.input_tree.setAcceptDrops(True)
        self.input_tree.viewport().setAcceptDrops(True)
        self.input_tree.setDragDropMode(QTreeWidget.DragDropMode.NoDragDrop)
        self.input_tree.setColumnWidth(COL_REMOVE, 32)
        self.input_tree.setColumnWidth(COL_FOLDER, 170)
        self.input_tree.setColumnWidth(COL_FRAMES, 110)
        self.input_tree.setColumnWidth(COL_TAKE, 80)
        self.input_tree.setColumnWidth(COL_VERSION, 110)
        self.input_tree.setColumnWidth(COL_AUDIO, 230)
        self.input_tree.setColumnWidth(COL_OUTPUT, 230)
        self.input_tree.header().setStretchLastSection(True)
        self.input_tree.header().setSectionResizeMode(COL_REMOVE, QHeaderView.ResizeMode.Fixed)
        queue_layout.addWidget(self.input_tree)

        for key in (QKeySequence.StandardKey.Delete, QKeySequence(Qt.Key.Key_Backspace)):
            delete_shortcut = QShortcut(QKeySequence(key), self.input_tree)
            delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            delete_shortcut.activated.connect(self.remove_selected)

        queue_buttons = QHBoxLayout()
        self.add_folder_btn = QPushButton("Add Folder...")
        self.add_folder_btn.clicked.connect(self.browse_input_folder)
        queue_buttons.addWidget(self.add_folder_btn)
        self.add_audio_btn = QPushButton("Add Audio...")
        self.add_audio_btn.clicked.connect(self.browse_audio_files)
        queue_buttons.addWidget(self.add_audio_btn)
        self.map_audio_btn = QPushButton()
        self.map_audio_btn.setToolTip("Choose folders for audio sources that aren't used by any row")
        self.map_audio_btn.clicked.connect(lambda: self.show_map_dialog())
        queue_buttons.addWidget(self.map_audio_btn)
        self.clear_queue_btn = QPushButton("Clear Queue")
        self.clear_queue_btn.clicked.connect(self.clear_queue)
        queue_buttons.addWidget(self.clear_queue_btn)
        queue_buttons.addStretch()
        queue_layout.addLayout(queue_buttons)
        self.layout.addWidget(queue_group, stretch=1)

        # --- Naming ---
        naming_group = QGroupBox("Naming")
        naming_layout = QFormLayout()
        naming_group.setLayout(naming_layout)

        self.final_check = QCheckBox("Final render  (names files Folder_Final_vN; the version is automatic unless you change it)")
        naming_layout.addRow(self.final_check)

        self.task_input = QLineEdit()
        self.task_input.setPlaceholderText("e.g. COMP, ACO, FX")
        # Keep characters that are illegal in filenames out of the task code
        self.task_input.setValidator(QRegularExpressionValidator(QRegularExpression(r'[^\\/:*?"<>|]*')))
        naming_layout.addRow("Task Code:", self.task_input)

        affix_layout = QHBoxLayout()
        self.prefix_input = QLineEdit()
        self.prefix_input.setPlaceholderText("optional, e.g. PROJ")
        self.prefix_input.setValidator(QRegularExpressionValidator(QRegularExpression(r'[^\\/:*?"<>|]*')))
        affix_layout.addWidget(self.prefix_input)
        affix_layout.addWidget(QLabel("Suffix:"))
        self.suffix_input = QLineEdit()
        self.suffix_input.setPlaceholderText("optional, e.g. forClient")
        self.suffix_input.setValidator(QRegularExpressionValidator(QRegularExpression(r'[^\\/:*?"<>|]*')))
        affix_layout.addWidget(self.suffix_input)
        naming_layout.addRow("Prefix:", affix_layout)

        self.naming_hint = QLabel()
        self.naming_hint.setStyleSheet("color: gray;")
        self.naming_hint.setWordWrap(True)
        naming_layout.addRow(self.naming_hint)
        self.layout.addWidget(naming_group)

        # --- Output ---
        output_group = QGroupBox("Output")
        output_layout = QHBoxLayout()
        output_group.setLayout(output_layout)
        self.output_path = QLineEdit()
        self.output_path.setPlaceholderText("Choose where rendered videos are saved")
        output_layout.addWidget(self.output_path)
        self.output_btn = QPushButton("Browse...")
        self.output_btn.clicked.connect(self.browse_output)
        output_layout.addWidget(self.output_btn)
        self.show_output_btn = QPushButton("Open Folder")
        self.show_output_btn.clicked.connect(self.open_output_folder)
        output_layout.addWidget(self.show_output_btn)
        self.layout.addWidget(output_group)

        # --- Encoding ---
        encoding_group = QGroupBox("Encoding")
        encoding_layout = QFormLayout()
        encoding_group.setLayout(encoding_layout)

        self.preset_combo = QComboBox()
        for preset in PRESETS:
            self.preset_combo.addItem(preset["label"], preset["key"])
        encoding_layout.addRow("Preset:", self.preset_combo)

        self.fps_input = QComboBox()
        self.fps_input.setEditable(True)
        self.fps_input.addItems(FPS_CHOICES)
        self.fps_input.setCurrentText("24")
        fps_validator = QDoubleValidator(0.001, 1000.0, 3)
        fps_validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        fps_validator.setLocale(QLocale.c())  # Always a dot decimal, whatever the system locale
        self.fps_input.setValidator(fps_validator)
        encoding_layout.addRow("Frames per Second:", self.fps_input)

        self.hwaccel_combo = QComboBox()
        self.hwaccel_combo.addItems(HWACCEL_CHOICES)
        self.hwaccel_label = QLabel("Hardware Acceleration:")
        encoding_layout.addRow(self.hwaccel_label, self.hwaccel_combo)
        self.layout.addWidget(encoding_group)

        # --- Run / cancel ---
        run_layout = QHBoxLayout()
        self.run_btn = QPushButton("Convert All")
        self.run_btn.setMinimumHeight(34)
        run_font = self.run_btn.font()
        run_font.setBold(True)
        self.run_btn.setFont(run_font)
        self.run_btn.clicked.connect(self.run_ffmpeg_batch)
        run_layout.addWidget(self.run_btn, stretch=1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumHeight(34)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_batch)
        run_layout.addWidget(self.cancel_btn)
        self.layout.addLayout(run_layout)

        # --- Status bar with progress ---
        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet("font-weight: bold; background: transparent;")
        self.layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(14)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                border: 1px solid #bbb;
                border-radius: 5px;
                background: #eee;
            }
            QProgressBar::chunk {
                background-color: #4caf50;
            }
        """)
        self.layout.addWidget(self.progress_bar)

        self.toggle_output_btn = QPushButton("Show FFmpeg Output")
        self.toggle_output_btn.setCheckable(True)
        self.toggle_output_btn.toggled.connect(self.toggle_ffmpeg_output)
        self.layout.addWidget(self.toggle_output_btn)

        self.ffmpeg_output = QPlainTextEdit()
        self.ffmpeg_output.setReadOnly(True)
        self.ffmpeg_output.setMaximumBlockCount(10000)
        self.ffmpeg_output.setVisible(False)
        self.layout.addWidget(self.ffmpeg_output, stretch=1)

        self.setLayout(self.layout)
        self.setAcceptDrops(True)

        self._load_settings()

        # Connect after settings load so restoring values doesn't fire half-built updates
        self.task_input.textChanged.connect(self.update_all_previews)
        self.prefix_input.textChanged.connect(self.update_all_previews)
        self.suffix_input.textChanged.connect(self.update_all_previews)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.output_path.textChanged.connect(self.update_all_previews)
        self.final_check.toggled.connect(self._on_final_toggled)
        self._on_preset_changed()
        self._on_final_toggled(self.final_check.isChecked())
        self._refresh_audio_widgets()

    # ---------- Settings ----------

    def _load_settings(self):
        s = self.settings
        self.output_path.setText(s.value("output_dir", "", str))
        self.task_input.setText(s.value("task_code", "", str))
        self.prefix_input.setText(s.value("prefix", "", str))
        self.suffix_input.setText(s.value("suffix", "", str))
        self.fps_input.setCurrentText(s.value("fps", "24", str))
        idx = self.preset_combo.findData(s.value("preset", "h264", str))
        if idx != -1:
            self.preset_combo.setCurrentIndex(idx)
        hw = s.value("hwaccel", HWACCEL_CHOICES[0], str)
        if hw in HWACCEL_CHOICES:
            self.hwaccel_combo.setCurrentText(hw)
        self.final_check.setChecked(s.value("final", False, bool))

    def _save_settings(self):
        s = self.settings
        s.setValue("output_dir", self.output_path.text().strip())
        s.setValue("task_code", self.task_input.text().strip())
        s.setValue("prefix", self.prefix_input.text().strip())
        s.setValue("suffix", self.suffix_input.text().strip())
        s.setValue("fps", self.fps_input.currentText().strip())
        s.setValue("preset", self.preset_combo.currentData())
        s.setValue("hwaccel", self.hwaccel_combo.currentText())
        s.setValue("final", self.final_check.isChecked())

    # ---------- Drag & drop / adding folders ----------

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.is_rendering():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls()]
        event.acceptProposedAction()
        # Let the drop finish first: a dialog opened from here would freeze the file manager
        QTimer.singleShot(0, lambda: self.handle_paths(paths))

    def handle_paths(self, paths):
        """ Add any mix of image sequence folders, frames and audio/video files, then map the audio """
        if self.is_rendering():
            return
        folders, audio, ignored = [], [], []
        for path in paths:
            if os.path.isdir(path):
                folders.append(path)
            elif os.path.isfile(path) and path.lower().endswith(IMAGE_EXTS):
                # Dropping a frame adds the folder it lives in
                folders.append(os.path.dirname(path))
            elif os.path.isfile(path) and path.lower().endswith(AUDIO_EXTS):
                audio.append(path)
            else:
                ignored.append(os.path.basename(path))

        # Folders first, so audio dropped together with them has something to map to
        if folders:
            self.add_folders(dict.fromkeys(folders))
        if audio:
            self.add_audio_files(audio)
        if ignored:
            self.status_label.setText(f"Ignored unsupported files: {', '.join(ignored)}")

    def browse_input_folder(self):
        options = QFileDialog.Option.DontUseNativeDialog
        folder = QFileDialog.getExistingDirectory(self, "Select Image Sequence Folder", options=options)
        if folder:
            self.add_folders([folder])

    def browse_audio_files(self):
        options = QFileDialog.Option.DontUseNativeDialog
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Audio/Video Files", self._audio_start_dir(), self._audio_filter(), options=options)
        if files:
            self.add_audio_files(files)

    def add_folders(self, paths):
        """ Add folders, then give the new rows any audio that was added earlier and is still unassigned """
        before = {self._folder_of(item) for item in self._queue_items()}
        for path in paths:
            self.add_folder(path)
        new = {self._folder_of(item) for item in self._queue_items()} - before
        # Only once all folders are in, so each source is compared with every candidate
        waiting = self._unassigned_audio()
        if new and waiting:
            mapped, _ = self._auto_map(waiting, only_folders=new)
            self.status_label.setText(f"Mapped {mapped} of {len(waiting)} waiting audio source(s) automatically.")
        self._refresh_audio_widgets()
        self.update_all_previews()

    def add_folder(self, path):
        if self.is_rendering():
            return
        path = os.path.normpath(path)
        key = norm_path(path)
        existing = {norm_path(self.input_tree.topLevelItem(i).data(COL_FOLDER, Qt.ItemDataRole.UserRole))
                    for i in range(self.input_tree.topLevelItemCount())}
        if key in existing:
            self.status_label.setText(f"Already in queue: {os.path.basename(path)}")
            return

        info, error = scan_sequence(path)
        self.seq_info[key] = info

        self.input_tree.blockSignals(True)
        item = QTreeWidgetItem(["", os.path.basename(path), "", "", "", "", "", ""])
        item.setToolTip(COL_FOLDER, path)
        item.setData(COL_FOLDER, Qt.ItemDataRole.UserRole, path)
        item.setData(COL_TAKE, Qt.ItemDataRole.UserRole, "tk01")
        item.setData(COL_VERSION, Qt.ItemDataRole.UserRole, None)  # None = automatic version
        item.setData(COL_AUDIO, Qt.ItemDataRole.UserRole, None)
        if info:
            item.setText(COL_FRAMES, f"{info['start']}-{info['end']} ({info['count']})")
            item.setToolTip(COL_FRAMES, os.path.join(path, info["pattern"]))
        else:
            item.setText(COL_FRAMES, "none")
        self.input_tree.addTopLevelItem(item)
        self.input_tree.blockSignals(False)

        self._set_remove_button(item)
        self._set_take_spinbox(item)
        self._set_version_spinbox(item)
        self._set_audio_combo(item)
        self._reset_status(item)

    # ---------- Row widgets ----------

    def _set_remove_button(self, item):
        remove_btn = QPushButton()
        remove_btn.setFixedSize(QSize(20, 20))
        remove_btn.setStyleSheet("QPushButton { border: none; background: transparent; }")
        remove_btn.setIcon(x_icon())
        remove_btn.setIconSize(QSize(16, 16))
        remove_btn.setToolTip("Remove from queue")
        remove_btn.clicked.connect(lambda: self._remove_item(item))
        self.input_tree.setItemWidget(item, COL_REMOVE, remove_btn)

    def _set_take_spinbox(self, item):
        # A real widget instead of inline editing, which drew the editor over the old text
        spin = NumberSpinBox("tk", 2, 999)
        spin.setFixedHeight(22)
        spin.setToolTip("Take number")
        spin.valueChanged.connect(lambda value: self._on_take_changed(item, value))
        self.input_tree.setItemWidget(item, COL_TAKE, spin)

    def _set_version_spinbox(self, item):
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        spin = NumberSpinBox("v", 1, 9999)
        spin.setFixedHeight(22)
        spin.valueChanged.connect(lambda value: self._set_version(item, value))
        layout.addWidget(spin, stretch=1)
        auto_btn = QPushButton("Auto")
        auto_btn.setFixedSize(QSize(40, 22))
        auto_btn.setToolTip("Go back to the automatic version number")
        auto_btn.clicked.connect(lambda: self._set_version(item, None))
        layout.addWidget(auto_btn)
        widget.spin = spin
        widget.auto_btn = auto_btn
        self.input_tree.setItemWidget(item, COL_VERSION, widget)

    def _set_audio_combo(self, item):
        combo = RowComboBox()
        combo.setFixedHeight(22)
        # "activated" only fires for the user's own choices, not when the list is refilled
        combo.activated.connect(lambda _: self._on_audio_chosen(item))
        self.input_tree.setItemWidget(item, COL_AUDIO, combo)

    def _set_row_widgets_enabled(self, enabled):
        for i in range(self.input_tree.topLevelItemCount()):
            item = self.input_tree.topLevelItem(i)
            for col in (COL_REMOVE, COL_TAKE, COL_VERSION, COL_AUDIO):
                widget = self.input_tree.itemWidget(item, col)
                if widget:
                    widget.setEnabled(enabled)

    # ---------- Audio sources ----------

    def _audio_filter(self):
        return f"Audio/Video Files ({' '.join(f'*{e}' for e in AUDIO_EXTS)})"

    def _audio_start_dir(self, item=None):
        if item is None and self.input_tree.topLevelItemCount():
            item = self.input_tree.topLevelItem(0)
        return os.path.dirname(self._folder_of(item)) if item else ""

    def _folder_of(self, item):
        return item.data(COL_FOLDER, Qt.ItemDataRole.UserRole)

    def _audio_of(self, item):
        return item.data(COL_AUDIO, Qt.ItemDataRole.UserRole)

    def _unassigned_audio(self):
        used = {self._audio_of(item) for item in self._queue_items()}
        return [audio for audio in self.audio_sources if audio not in used]

    def _register_audio(self, files):
        """ Add files to the list of sources. Returns the usable ones; warns once about the rest. """
        known = {norm_path(path): path for path in self.audio_sources}
        usable, silent = [], []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for file in files:
                file = os.path.normpath(file)
                key = norm_path(file)
                if key not in known:
                    if not self._audio_file_has_audio(file):
                        silent.append(os.path.basename(file))
                        continue
                    known[key] = file
                    self.audio_sources.append(file)
                if known[key] not in usable:
                    usable.append(known[key])
        finally:
            QApplication.restoreOverrideCursor()
        if silent:
            QMessageBox.warning(self, "No audio found",
                                "These files have no audio stream and were not added:\n\n" + "\n".join(silent))
        return usable

    def add_audio_files(self, files):
        """ Add audio sources and map them to folders by name, asking about the ones that don't match """
        if self.is_rendering():
            return
        added = self._register_audio(files)
        unassigned = self._unassigned_audio()
        added = [audio for audio in added if audio in unassigned]
        mapped, unresolved = self._auto_map(added)
        self._refresh_audio_widgets()
        self.update_all_previews()
        if not added:
            return
        if not self._queue_items():
            self.status_label.setText(
                f"{len(added)} audio source(s) added. They will be mapped when you add matching folders.")
            return
        self.status_label.setText(f"Mapped {mapped} of {len(added)} audio source(s) automatically.")
        if unresolved:
            self.show_map_dialog(unresolved)

    def _auto_map(self, audio_paths, only_folders=None):
        """ Map audio to rows that have none yet. Returns (number mapped, {unresolved audio: suggestion}). """
        items = {self._folder_of(item): item for item in self._queue_items()}
        available = {folder for folder, item in items.items()
                     if not self._audio_of(item) and (only_folders is None or folder in only_folders)}
        mapping, unresolved = match_audio(audio_paths, list(items), available, self.prefix_input.text())
        for audio, folder in mapping.items():
            self._assign_audio(items[folder], audio)
        return len(mapping), unresolved

    def show_map_dialog(self, suggestions=None):
        """ Manual mapping for the given sources, or for every source no row is using """
        if self.is_rendering():
            return
        items = {self._folder_of(item): item for item in self._queue_items()}
        current = {folder: self._audio_of(item) for folder, item in items.items()}
        if suggestions is None:
            unassigned = self._unassigned_audio()
            available = {folder for folder, audio in current.items() if not audio}
            mapping, unresolved = match_audio(unassigned, list(items), available, self.prefix_input.text())
            suggestions = {audio: mapping.get(audio) or unresolved.get(audio) for audio in unassigned}
        if not suggestions:
            return
        dialog = AudioMapDialog(suggestions, list(items), current, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        for audio, choice in dialog.choices().items():
            if choice == AUDIO_DISCARD:
                self.audio_sources.remove(audio)
            elif choice:
                self._assign_audio(items[choice], audio)
        self._refresh_audio_widgets()
        self.update_all_previews()

    def _assign_audio(self, item, audio):
        """ Set a row's audio source (None for no audio). Callers refresh the widgets afterwards. """
        item.setData(COL_AUDIO, Qt.ItemDataRole.UserRole, audio)
        # Auto-increase the take number from the audio source name (e.g. a previous take's render)
        take_match = re.search(r'tk(\d+)', os.path.basename(audio), re.IGNORECASE) if audio else None
        if take_match:
            self._set_take(item, f"tk{min(int(take_match.group(1)) + 1, 999):02d}")

    def _on_audio_chosen(self, item):
        choice = self.input_tree.itemWidget(item, COL_AUDIO).currentData()
        if choice == AUDIO_BROWSE:
            self._browse_audio(item)
        elif choice != self._audio_of(item):
            self._assign_audio(item, choice)
        self._refresh_audio_widgets()
        self.update_all_previews()

    def _browse_audio(self, item):
        options = QFileDialog.Option.DontUseNativeDialog
        file, _ = QFileDialog.getOpenFileName(
            self, "Select Audio/Video File", self._audio_start_dir(item), self._audio_filter(), options=options)
        usable = self._register_audio([file]) if file else []
        if not usable:
            return
        self._assign_audio(item, usable[0])
        if not self.final_check.isChecked() and not re.search(r'tk\d+', os.path.basename(file), re.IGNORECASE):
            text, ok = QInputDialog.getText(self, "Take Number", "Enter take number (digits only, e.g., 1):")
            if ok and text.strip().isdigit():
                self._set_take(item, f"tk{min(max(int(text), 1), 999):02d}")

    def _refresh_audio_widgets(self):
        """ Refill every row's dropdown and the unassigned counter """
        labels = display_names(self.audio_sources)
        for item in self._queue_items():
            combo = self.input_tree.itemWidget(item, COL_AUDIO)
            audio = self._audio_of(item)
            combo.clear()
            combo.addItem("No audio", None)
            for path in self.audio_sources:
                combo.addItem(labels[path], path)
                combo.setItemData(combo.count() - 1, path, Qt.ItemDataRole.ToolTipRole)
            combo.insertSeparator(combo.count())
            combo.addItem("Browse...", AUDIO_BROWSE)
            combo.setCurrentIndex(self.audio_sources.index(audio) + 1 if audio else 0)
            combo.setToolTip(audio or "Choose an audio source for this folder")
        unassigned = self._unassigned_audio()
        self.map_audio_btn.setText(f"Map Unassigned Audio ({len(unassigned)})...")
        self.map_audio_btn.setVisible(bool(unassigned))
        self.map_audio_btn.setEnabled(bool(self._queue_items()))

    # ---------- Removing rows ----------

    def _remove_item(self, item):
        if self.is_rendering():
            return
        idx = self.input_tree.indexOfTopLevelItem(item)
        if idx != -1:
            self.input_tree.takeTopLevelItem(idx)
            # The row's audio stays available for other rows
            self._refresh_audio_widgets()
            self.update_all_previews()

    def remove_selected(self):
        for item in self.input_tree.selectedItems():
            self._remove_item(item)

    def clear_queue(self):
        if self.is_rendering():
            return
        self.input_tree.clear()
        self.audio_sources.clear()
        self._refresh_audio_widgets()
        self.status_label.setText("")
        self.progress_bar.setValue(0)

    # ---------- Take number / naming ----------

    def _on_take_changed(self, item, value):
        item.setData(COL_TAKE, Qt.ItemDataRole.UserRole, f"tk{value:02d}")
        self.update_all_previews()

    def _set_take(self, item, take):
        item.setData(COL_TAKE, Qt.ItemDataRole.UserRole, take)
        spin = self.input_tree.itemWidget(item, COL_TAKE)
        if spin:
            spin.blockSignals(True)
            spin.setValue(int(take[2:]))
            spin.blockSignals(False)

    def _set_version(self, item, version):
        """ Pin a row's final version, or None to go back to automatic """
        item.setData(COL_VERSION, Qt.ItemDataRole.UserRole, version)
        self.update_all_previews()

    def _show_version(self, item, name):
        """ Show the version used in the output name without it counting as a manual change """
        widget = self.input_tree.itemWidget(item, COL_VERSION)
        manual = item.data(COL_VERSION, Qt.ItemDataRole.UserRole)
        version = manual or int(re.search(r".*_Final_v(\d+)", name).group(1))
        if widget.spin.value() != version:
            widget.spin.blockSignals(True)
            widget.spin.setValue(version)
            widget.spin.blockSignals(False)
        widget.auto_btn.setVisible(manual is not None)
        widget.spin.setToolTip("Version set manually" if manual else
                               "Automatic: one higher than the latest version in the output folder. "
                               "Change it to set your own.")

    def _current_preset(self):
        return PRESETS_BY_KEY[self.preset_combo.currentData()]

    def _output_name_for(self, item, taken_names):
        """ Single source of truth for output filenames (used by the preview and the render) """
        folder = item.data(COL_FOLDER, Qt.ItemDataRole.UserRole)
        base_name = os.path.basename(os.path.normpath(folder))
        ext = self._current_preset()["ext"]
        prefix, suffix = self._name_affixes()
        if self.final_check.isChecked():
            # The prefix is part of the versioned name; the suffix doesn't affect numbering
            version = (item.data(COL_VERSION, Qt.ItemDataRole.UserRole)
                       or next_final_version(prefix + base_name, taken_names))
            return f"{prefix}{base_name}_Final_v{version}{suffix}.{ext}"
        take_number = item.data(COL_TAKE, Qt.ItemDataRole.UserRole) or "tk01"
        task_code = self.task_input.text().strip() or "TASK"
        return f"{prefix}{base_name}_{take_number}_{task_code}{suffix}.{ext}"

    def _name_affixes(self):
        """ Returns ("PREFIX_", "_SUFFIX"), or empty strings when unused """
        prefix = clean_name_part(self.prefix_input.text())
        suffix = clean_name_part(self.suffix_input.text())
        return (f"{prefix}_" if prefix else ""), (f"_{suffix}" if suffix else "")

    def _compute_output_names(self, items):
        output_dir = self.output_path.text().strip()
        try:
            taken = os.listdir(output_dir) if output_dir and os.path.isdir(output_dir) else []
        except OSError:
            taken = []
        names = [None] * len(items)
        # Manual versions first, so automatic rows with the same folder name number around them
        order = sorted(range(len(items)),
                       key=lambda i: items[i].data(COL_VERSION, Qt.ItemDataRole.UserRole) is None)
        for i in order:
            names[i] = self._output_name_for(items[i], taken)
            # Later rows with the same folder name get the next version / are flagged as clashes
            taken.append(names[i])
        return names

    def _queue_items(self):
        return [self.input_tree.topLevelItem(i) for i in range(self.input_tree.topLevelItemCount())]

    def update_all_previews(self):
        items = self._queue_items()
        names = self._compute_output_names(items)
        counts = {}
        for name in names:
            counts[name.lower()] = counts.get(name.lower(), 0) + 1
        final = self.final_check.isChecked()
        output_dir = self.output_path.text().strip()
        self.input_tree.blockSignals(True)
        for item, name in zip(items, names):
            item.setText(COL_OUTPUT, name)
            if final:
                self._show_version(item, name)
            if counts[name.lower()] > 1:
                item.setForeground(COL_OUTPUT, QColor("red"))
                item.setToolTip(COL_OUTPUT, "Another row in the queue has the same output name")
            elif final and output_dir and os.path.exists(os.path.join(output_dir, name)):
                # Only possible with a manual version
                item.setForeground(COL_OUTPUT, QColor("darkorange"))
                item.setToolTip(COL_OUTPUT, "This version already exists and will be overwritten")
            else:
                item.setForeground(COL_OUTPUT, QBrush())  # theme default
                item.setToolTip(COL_OUTPUT, "")
        self.input_tree.blockSignals(False)
        self._update_naming_hint()

    def _update_naming_hint(self):
        ext = self._current_preset()["ext"]
        prefix, suffix = self._name_affixes()
        if self.final_check.isChecked():
            self.naming_hint.setText(
                f"Files will be named  {prefix}FolderName_Final_vN{suffix}.{ext}  — N is one higher than the "
                f"latest version already in the output folder, or the number you set in the Version column.")
        else:
            task = self.task_input.text().strip() or "TASK"
            self.naming_hint.setText(f"Files will be named  {prefix}FolderName_tkXX_{task}{suffix}.{ext}")

    def _on_final_toggled(self, checked):
        self.task_input.setEnabled(not checked)
        self.input_tree.setColumnHidden(COL_TAKE, checked)
        self.input_tree.setColumnHidden(COL_VERSION, not checked)
        self.update_all_previews()

    def _on_preset_changed(self, *_):
        is_h264 = self._current_preset()["codec"] == "h264"
        self.hwaccel_combo.setEnabled(is_h264)
        self.hwaccel_label.setEnabled(is_h264)
        self.update_all_previews()

    # ---------- Misc UI ----------

    def browse_output(self):
        options = QFileDialog.Option.DontUseNativeDialog
        folder = QFileDialog.getExistingDirectory(
            self, "Select Output Folder", self.output_path.text().strip(), options=options)
        if folder:
            self.output_path.setText(os.path.normpath(folder))

    def toggle_ffmpeg_output(self, checked):
        self.toggle_output_btn.setText("Hide FFmpeg Output" if checked else "Show FFmpeg Output")
        self.ffmpeg_output.setVisible(checked)

    def open_output_folder(self):
        folder = self.output_path.text().strip()
        if os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        else:
            QMessageBox.warning(self, "Warning", "Output folder does not exist.")

    def _set_status(self, item, text, color=None):
        item.setText(COL_STATUS, text)
        item.setForeground(COL_STATUS, QBrush(QColor(color)) if color else QBrush())

    def _reset_status(self, item):
        item.setIcon(COL_FOLDER, QIcon())
        info = self.seq_info.get(norm_path(item.data(COL_FOLDER, Qt.ItemDataRole.UserRole)))
        if info is None:
            self._set_status(item, "No images found", "red")
        elif info["missing"]:
            self._set_status(item, f"{info['missing']} missing frames", "darkorange")
            item.setToolTip(COL_STATUS, f"Rendering will stop at the first gap (frame {info['first_gap']}).")
        else:
            self._set_status(item, "Ready")

    def _audio_file_has_audio(self, file):
        try:
            result = subprocess.run(
                [FFPROBE, "-v", "error", "-select_streams", "a",
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", file],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=CREATE_NO_WINDOW
            )
            return "audio" in result.stdout
        except Exception:
            return False

    def _nvenc_available(self):
        if FFmpegGUI._nvenc_ok is None:
            ok = False
            try:
                result = subprocess.run(
                    [FFMPEG, '-hide_banner', '-encoders'],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    creationflags=CREATE_NO_WINDOW
                )
                if "h264_nvenc" in result.stdout:
                    # Make sure NVENC actually works on this machine (some GPUs reject tiny frames)
                    test_result = subprocess.run(
                        [FFMPEG, "-hide_banner", "-f", "lavfi", "-i", "testsrc=duration=1:size=256x256:rate=1",
                         "-c:v", "h264_nvenc", "-f", "null", "-"],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        creationflags=CREATE_NO_WINDOW
                    )
                    ok = test_result.returncode == 0
            except Exception:
                ok = False
            FFmpegGUI._nvenc_ok = ok
        return FFmpegGUI._nvenc_ok

    # ---------- Batch rendering ----------

    def is_rendering(self):
        return self.process is not None

    def _set_controls_enabled(self, enabled):
        for widget in (self.run_btn, self.add_folder_btn, self.add_audio_btn, self.map_audio_btn,
                       self.clear_queue_btn, self.task_input,
                       self.prefix_input, self.suffix_input,
                       self.final_check, self.output_path, self.output_btn, self.preset_combo,
                       self.fps_input, self.hwaccel_combo):
            widget.setEnabled(enabled)
        if enabled:
            # Restore the state-dependent enables
            self._on_preset_changed()
            self._on_final_toggled(self.final_check.isChecked())
            self._refresh_audio_widgets()
        self.cancel_btn.setEnabled(not enabled)
        self._set_row_widgets_enabled(enabled)

    def run_ffmpeg_batch(self):
        if self.is_rendering():
            return
        output_dir = self.output_path.text().strip()
        if not os.path.isdir(output_dir):
            QMessageBox.critical(self, "Error", "Please choose a valid output folder.")
            return

        fps = parse_fps(self.fps_input.currentText())
        if not fps:
            QMessageBox.critical(self, "Error", "Frames per second must be a number greater than 0.")
            return

        items = self._queue_items()
        if not items:
            QMessageBox.critical(self, "Error", "No input folders in the queue.")
            return

        # Re-scan folders in case frames changed since they were added
        for item in items:
            folder = item.data(COL_FOLDER, Qt.ItemDataRole.UserRole)
            info, _ = scan_sequence(folder)
            self.seq_info[norm_path(folder)] = info
            self._reset_status(item)

        names = self._compute_output_names(items)
        self.update_all_previews()

        empty = [item.text(COL_FOLDER) for item in items
                 if self.seq_info.get(norm_path(item.data(COL_FOLDER, Qt.ItemDataRole.UserRole))) is None]
        if empty:
            QMessageBox.critical(self, "Error", "No numbered image files found in:\n\n" + "\n".join(empty))
            return

        lowered = [n.lower() for n in names]
        clashes = sorted({n for n in names if lowered.count(n.lower()) > 1})
        if clashes:
            QMessageBox.critical(
                self, "Error",
                "These output names are used by more than one row; change a take or version number:\n\n" + "\n".join(clashes))
            return

        warnings = []
        gaps = []
        for item in items:
            info = self.seq_info[norm_path(item.data(COL_FOLDER, Qt.ItemDataRole.UserRole))]
            if info["missing"]:
                gaps.append(f"{item.text(COL_FOLDER)}: {info['missing']} missing, "
                            f"render stops at frame {info['first_gap'] - 1}")
        if gaps:
            warnings.append("Some sequences have missing frames:\n" + "\n".join(gaps))
        existing = [n for n in names if os.path.exists(os.path.join(output_dir, n))]
        if existing:
            warnings.append("These files already exist and will be overwritten:\n" + "\n".join(existing))
        unassigned = self._unassigned_audio()
        if unassigned:
            warnings.append("These audio sources aren't used by any row:\n"
                            + "\n".join(os.path.basename(audio) for audio in unassigned))
        if warnings:
            answer = QMessageBox.question(
                self, "Continue?", "\n\n".join(warnings) + "\n\nContinue anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return

        preset = self._current_preset()
        codec = preset["codec"]
        if codec == "h264":
            hwaccel = self.hwaccel_combo.currentText()
            if hwaccel == "NVIDIA (h264_nvenc)":
                use_nvenc = True
            elif hwaccel == "Auto-detect":
                self.status_label.setText("Checking for NVIDIA encoder...")
                QApplication.processEvents()
                use_nvenc = self._nvenc_available()
            else:
                use_nvenc = False
            codec = "h264_nvenc" if use_nvenc else "libx264"

        self._save_settings()
        self.jobs = []
        for item, name in zip(items, names):
            folder = item.data(COL_FOLDER, Qt.ItemDataRole.UserRole)
            info = self.seq_info[norm_path(folder)]
            output_file = os.path.join(output_dir, name)
            audio_file = item.data(COL_AUDIO, Qt.ItemDataRole.UserRole)
            args = self._build_ffmpeg_args(folder, info, audio_file, output_file, preset, codec, fps)
            self.jobs.append({"item": item, "args": args, "output": output_file, "frames": info["render_frames"],
                              "existed_before": os.path.exists(output_file)})
            self._set_status(item, "Queued")

        self.job_index = -1
        self.cancel_requested = False
        self.batch_results = {"done": 0, "failed": 0}
        self.ffmpeg_output.clear()
        self._set_controls_enabled(False)
        self._start_next_job()

    def _build_ffmpeg_args(self, folder, info, audio_file, output_file, preset, codec, fps):
        fps_str, fps_val = fps
        args = ["-hide_banner", "-y"]
        if info["ext"].lower() == ".exr":
            # EXR frames are linear; convert to sRGB so the video isn't dark
            args += ["-apply_trc", "iec61966_2_1"]
        args += [
            "-framerate", fps_str,
            "-start_number", str(info["start"]),
            "-i", os.path.join(folder, info["pattern"]),
        ]
        if audio_file:
            args += ["-i", audio_file, "-map", "0:v:0", "-map", "1:a:0?"]
        args += ["-c:v", codec, *preset["args"]]
        if preset["even"]:
            args += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        args += ["-pix_fmt", preset["pix_fmt"]]
        if audio_file:
            args += preset["audio"]
        # The image sequence always sets the duration, even if the audio is longer
        args += ["-t", f"{info['render_frames'] / fps_val:.6f}", output_file]
        return args

    def _start_next_job(self):
        self.job_index += 1
        if self.job_index >= len(self.jobs):
            self._finish_batch()
            return
        job = self.jobs[self.job_index]
        item = job["item"]
        self.progress_bar.setMaximum(max(job["frames"], 1))
        self.progress_bar.setValue(0)
        self.status_label.setText(
            f"Rendering {self.job_index + 1} of {len(self.jobs)}: {item.text(COL_FOLDER)}")
        self._set_status(item, "Rendering 0%", "blue")
        self.input_tree.scrollToItem(item)
        self.ffmpeg_output.appendPlainText(
            f"\n=== {item.text(COL_FOLDER)} ===\n$ ffmpeg {subprocess.list2cmdline(job['args'])}\n")

        self._read_buffer = ""
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._on_process_output)
        self.process.finished.connect(self._on_process_finished)
        self.process.errorOccurred.connect(self._on_process_error)
        self.process.start(FFMPEG, job["args"])

    def _on_process_output(self):
        if not self.process:
            return
        data = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._read_buffer += data
        # ffmpeg ends progress lines with \r rather than \n
        parts = re.split(r'[\r\n]', self._read_buffer)
        self._read_buffer = parts.pop()
        job = self.jobs[self.job_index]
        for line in parts:
            if not line.strip():
                continue
            self.ffmpeg_output.appendPlainText(line.rstrip())
            frame_match = re.search(r'frame=\s*(\d+)', line)
            if frame_match:
                current = min(int(frame_match.group(1)), job["frames"])
                self.progress_bar.setValue(current)
                self._set_status(job["item"], f"Rendering {current * 100 // max(job['frames'], 1)}%", "blue")

    def _on_process_error(self, error):
        # Only FailedToStart skips the finished signal
        if error == QProcess.ProcessError.FailedToStart:
            self._job_done(False, f"Could not start ffmpeg: {self.process.errorString()}")

    def _on_process_finished(self, exit_code, exit_status):
        if self._read_buffer.strip():
            self.ffmpeg_output.appendPlainText(self._read_buffer.rstrip())
            self._read_buffer = ""
        ok = exit_status == QProcess.ExitStatus.NormalExit and exit_code == 0
        self._job_done(ok, f"ffmpeg exited with code {exit_code}")

    def _job_done(self, ok, error_msg):
        job = self.jobs[self.job_index]
        item = job["item"]
        if self.process:
            self.process.deleteLater()
            self.process = None

        if self.cancel_requested:
            self._set_status(item, "Cancelled", "darkorange")
            # Don't leave a half-written video behind
            try:
                if os.path.exists(job["output"]):
                    os.remove(job["output"])
            except OSError:
                pass
            for later in self.jobs[self.job_index + 1:]:
                self._set_status(later["item"], "Skipped", "gray")
            self.job_index = len(self.jobs)
            self._finish_batch()
            return

        if ok:
            self.batch_results["done"] += 1
            self.progress_bar.setValue(self.progress_bar.maximum())
            self._set_status(item, "Done", "green")
            item.setIcon(COL_FOLDER, check_icon())
        else:
            # Keep going with the rest of the queue; the log has the details
            self.batch_results["failed"] += 1
            self._set_status(item, "Failed (see FFmpeg output)", "red")
            item.setToolTip(COL_STATUS, error_msg)
            item.setIcon(COL_FOLDER, x_icon())
            self.ffmpeg_output.appendPlainText(f"!!! {error_msg}")
            # Remove broken new files so they don't count as a Final version (keep files that were already there)
            if not job["existed_before"]:
                try:
                    if os.path.exists(job["output"]):
                        os.remove(job["output"])
                except OSError:
                    pass
        self._start_next_job()

    def _finish_batch(self):
        self.process = None
        self._set_controls_enabled(True)
        done, failed = self.batch_results["done"], self.batch_results["failed"]
        if self.cancel_requested:
            self.status_label.setText(f"Cancelled. {done} finished before cancelling.")
        elif failed:
            self.status_label.setText(f"Finished with errors: {done} done, {failed} failed.")
            if not self.toggle_output_btn.isChecked():
                self.toggle_output_btn.setChecked(True)
            QMessageBox.warning(self, "Renders failed",
                                f"{failed} render(s) failed. Check the FFmpeg output for details.")
        else:
            self.status_label.setText(f"All {done} renders finished.")
        # Versions in the output folder may have changed
        self.update_all_previews()

    def cancel_batch(self):
        if self.process:
            self.cancel_requested = True
            self.status_label.setText("Cancelling...")
            self.process.kill()

    def closeEvent(self, event):
        if self.is_rendering():
            answer = QMessageBox.question(
                self, "Rendering in progress", "A render is still running. Cancel it and quit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.cancel_requested = True
            self.process.kill()
            self.process.waitForFinished(3000)
        self._save_settings()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(resource_path("SadAlchemist.ico")))
    missing = [name for name, path in (("ffmpeg", FFMPEG), ("ffprobe", FFPROBE)) if not path]
    if missing:
        QMessageBox.critical(
            None, "Error",
            f"Could not find {' and '.join(missing)}.\n\n"
            "Place the binaries in the ffmpeg_win (Windows) or ffmpeg_osx (macOS) folder, "
            "or install ffmpeg so it is on your PATH.")
        sys.exit(1)
    window = FFmpegGUI()
    window.show()
    sys.exit(app.exec())
