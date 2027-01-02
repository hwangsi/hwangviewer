"""What is shown, for a talk: a movie (MP4, GIF) of a series or a clip, and pictures on
PowerPoint slides.

Nothing is taken from the screen.  A second grid, which nobody sees, gets what the panels
show (_Stage), and the pictures are made there: as large as they are wanted, while what
the user looks at stays as it is.  Who the patient is goes in only if it is asked for.

Runs in the viewer process only.  Words on the screen: STRINGS, as in hv_tools.
"""

import os
import queue
import threading
from collections import deque

import numpy as np
from PyQt6.QtCore import QBuffer, QIODevice, QObject, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                             QFileDialog, QFormLayout, QHBoxLayout, QLabel, QMessageBox, QProgressDialog, QRadioButton,
                             QSpinBox, QVBoxLayout)

import hv_movie
import hv_pptx
from hv_collection import there_now

# key: Korean, English, Spanish, Japanese, Chinese
_TEXTS = {
    'movie_title': ("동영상으로 저장", "Save as a movie", "Guardar como vídeo", "動画として保存", "保存为视频"),
    'movie_active': ("활성 패널", "Active panel", "Panel activo", "アクティブパネル", "活动面板"),
    'movie_whole': (
        "화면 전체 (묶은 패널은 함께 넘어감)", "All panels (those of the sync group move together)",
        "Todos los paneles (los sincronizados se mueven juntos)", "画面全体 (同期したパネルは一緒に動く)",
        "整个画面（已同步的面板一起翻动）"),
    'movie_what': ("무엇을", "What", "Qué", "対象", "内容"),
    'movie_from': ("처음 – 끝", "From – to", "Desde – hasta", "最初 – 最後", "从 – 到"),
    'movie_speed': ("속도", "Speed", "Velocidad", "速度", "速度"),
    'movie_rate': (" 장/초", " per second", " por segundo", " 枚/秒", " 幅/秒"),
    'movie_back': (
        "끝까지 갔다가 되돌아오기", "To the end and back again", "Hasta el final y de vuelta", "最後まで行って戻る",
        "到末尾后再返回"),
    'movie_size': ("긴 변", "Longest side", "Lado mayor", "長辺", "长边"),
    'movie_kind': ("형식", "Format", "Formato", "形式", "格式"),
    'movie_mp4': (
        "MP4 (PowerPoint에서 재생, 작고 선명함)", "MP4 (plays in PowerPoint, small and sharp)",
        "MP4 (se reproduce en PowerPoint, pequeño y nítido)", "MP4 (PowerPoint で再生、小さく鮮明)",
        "MP4（可在 PowerPoint 中播放，体积小且清晰）"),
    'movie_gif': (
        "GIF (그림처럼 붙임, 회색 128단계, 파일이 큼)", "GIF (used like a picture, 128 greys, larger files)",
        "GIF (se usa como imagen, 128 grises, archivos grandes)", "GIF (画像として貼り付け、128 階調、ファイルは大きい)",
        "GIF（像图片一样插入，128 级灰度，文件较大）"),
    'movie_sum': (
        "{n}장, {s}초", "{n} frames, {s} s", "{n} fotogramas, {s} s", "{n} 枚、{s} 秒", "{n} 帧，{s} 秒"),
    'save_tags': (
        "글자 넣기 (환자 이름과 번호 포함)", "With the text (it has the patient's name and ID)",
        "Con el texto (incluye nombre e ID del paciente)", "文字を入れる (患者名と ID を含む)", "包含文字（含患者姓名和 ID）"),
    'save_marks': (
        "주석과 측정 넣기", "With annotations and measurements", "Con anotaciones y medidas", "注釈と計測を入れる",
        "包含标注和测量"),
    'save_burned': (
        "영상 안에 찍힌 글자(초음파 화면의 환자 이름 등)는 그대로 들어갑니다.",
        "Text that is part of the image (the patient's name on an ultrasound screen) stays in it.",
        "El texto que forma parte de la imagen (el nombre en una pantalla de ecografía) se conserva.",
        "画像に焼き込まれた文字 (超音波画面の患者名など) はそのまま残ります。",
        "图像中自带的文字（如超声画面上的患者姓名）会原样保留。"),
    'save_button': ("저장…", "Save…", "Guardar…", "保存…", "保存…"),
    'save_cancel': ("취소", "Cancel", "Cancelar", "キャンセル", "取消"),
    'save_making': ("만드는 중…", "Working…", "Creando…", "作成中…", "正在生成…"),
    'save_unreadable': (
        "{image}을(를) 읽지 못해 저장하지 않았습니다. 파일이 손상되었거나 드라이브가 끊겼을 수 있습니다.",
        "Nothing was saved: {image} cannot be read. The file may be damaged, or its drive not connected.",
        "No se ha guardado nada: no se puede leer {image}. El archivo puede estar dañado o la unidad desconectada.",
        "{image} を読めないため保存しませんでした。ファイルが壊れているか、ドライブが外れている可能性があります。",
        "无法读取 {image}，未保存。文件可能已损坏，或驱动器已断开。"),
    'save_beside': (
        "저장하는 사이에 같은 이름의 다른 파일이 생겨, 그 파일은 두고 다음 이름으로 저장했습니다.\n{path}",
        "Another file with this name has appeared in the meantime. It was left as it is, and this one is called\n{path}",
        "Mientras tanto ha aparecido otro archivo con ese nombre. Se ha dejado como está, y este se llama\n{path}",
        "保存中に同じ名前の別のファイルができたため、それは残し、次の名前で保存しました。\n{path}",
        "保存期间出现了另一个同名文件，已保留该文件，并以下面的名称保存。\n{path}"),
    'save_replace': (
        "{name} 파일이 이미 있습니다. 바꿔 쓸까요?", "{name} is there already. Replace it?",
        "{name} ya existe. ¿Desea reemplazarlo?", "{name} はすでにあります。置き換えますか？", "{name} 已存在。要替换吗？"),
    'save_none': (
        "저장하지 않았습니다: {path}", "Not saved: {path}", "No se ha guardado: {path}", "保存していません: {path}",
        "未保存: {path}"),
    'save_remains': (
        "저장하지 않았고, 지우지 못한 파일이 남아 있습니다: {path}", "Not saved, and a file that could not be deleted is left: {path}",
        "No se ha guardado y queda un archivo que no se pudo eliminar: {path}",
        "保存しておらず、削除できなかったファイルが残っています: {path}", "未保存，并留有无法删除的文件: {path}"),
    'save_stopped': (
        "저장을 그만두었습니다. 파일은 남지 않습니다", "Stopped; no file is left", "Cancelado; no queda ningún archivo",
        "保存を中止しました。ファイルは残りません", "已停止，未留下文件"),
    'save_left': (
        "쓰다 만 파일을 다른 프로그램이 잡고 있어 지우지 못했습니다. 환자 영상이 들어 있을 수 있으니 직접 지워 주세요.\n{path}",
        "The unfinished file could not be deleted, as another program is using it. It may show images of the "
        "patient: please delete it yourself.\n{path}",
        "No se ha podido eliminar el archivo incompleto porque otro programa lo está usando. Puede contener imágenes "
        "del paciente: elimínelo usted mismo.\n{path}",
        "書きかけのファイルは、別のプログラムが使用中のため削除できませんでした。患者の画像が含まれることがあるので、手動で削除してください。\n{path}",
        "未完成的文件正被其他程序占用，无法删除。其中可能含有患者图像，请手动删除。\n{path}"),
    'movie_no_encoder': (
        "이 PC에는 MP4를 만드는 기능이 없습니다. Windows의 N 에디션이면 '미디어 기능 팩'을 설치하면 됩니다. GIF로는 저장할 수 있습니다.",
        "This PC cannot make MP4 files. On an \"N\" edition of Windows, install the Media Feature Pack. "
        "GIF works without it.",
        "Este PC no puede crear archivos MP4. En una edición \"N\" de Windows, instale el Media Feature Pack. "
        "GIF funciona sin él.",
        "この PC では MP4 を作成できません。Windows の N エディションでは「メディア機能パック」を入れてください。GIF なら保存できます。",
        "此电脑无法生成 MP4。Windows N 版请安装“媒体功能包”。GIF 不受影响。"),
    'slides_title': (
        "PowerPoint로 저장", "Save as PowerPoint slides", "Guardar como PowerPoint", "PowerPoint として保存",
        "保存为 PowerPoint"),
    'slides_keys': (
        "이 탭의 대표 영상 {n}장", "The {n} key images of this tab", "Las {n} imágenes clave de esta pestaña",
        "このタブのキー画像 {n} 枚", "此标签页的 {n} 幅关键图像"),
    'slides_whole': (
        "지금 화면을 한 장에 (패널마다 그림 하나)", "All panels on one slide (a picture for each)",
        "Todos los paneles en una diapositiva (una imagen por panel)", "今の画面を 1 枚に (パネルごとに画像 1 つ)",
        "当前画面放在一张幻灯片上（每个面板一幅图）"),
    'slides_per': (
        "슬라이드 한 장에", "Images on a slide", "Imágenes por diapositiva", "1 スライドの画像数", "每张幻灯片的图像数"),
    'slides_hint': (
        "제목을 쓸 자리를 비워 둡니다. 쓰지 않으면 슬라이드 쇼에 나오지 않습니다.",
        "There is an empty place for a title. It is not seen in a show until something is written in it.",
        "Queda un espacio vacío para el título; no aparece en la presentación si no se escribe nada.",
        "タイトルの枠を空けてあります。何も書かなければスライドショーには出ません。",
        "留有空白标题框；不填写时放映中不会显示。"),
}
LANGUAGES = 'ko', 'en', 'es', 'ja', 'zh'
STRINGS = {lang: {key: texts[i] for key, texts in _TEXTS.items()} for i, lang in enumerate(LANGUAGES)}

_SIZES = 1920, 1280, 960, 640, 480
_ON_SLIDES = 1600               # the longest side of a picture there


def pool_of(panel):
    """What paging goes through, as indices of the series: the frames of the clip that is shown, the
    images with the b-value that is chosen, or all of it."""
    clip = panel.clip_range()
    if clip is not None:
        return list(range(*clip))
    if panel._active_bval_filter is not None and panel.dwi_info:
        pool = panel.dwi_info['b_value_slices'].get(panel._active_bval_filter)
        if pool:
            return list(pool)
    return list(range(len(panel.series)))


def _has_text_in_it(images):
    """Whether one of [(path, header), ...] may have the name of the patient in the picture."""
    seen = {id(of): of for of in (getattr(ds, 'ds', ds) for _path, ds in images)}       # (of a clip: the file's)
    return any(str(ds.get('Modality') or '') == 'US'
               or str(ds.get('BurnedInAnnotation') or '').strip().upper() == 'YES' for ds in seen.values())


class Unreadable(Exception):
    """str() of it is the number of the image, as it is on the screen"""


def _look_at(panels):
    """Nobody would notice in the middle of a movie that one says that an image cannot be read."""
    for p in panels:
        if p.series and p._raw_pix is None:
            at, total = p._virtual_idx_total()
            raise Unreadable(f'Img {at + 1} / {total}')


# ─────────────────────────────────────────────────────────────
#  Pictures
# ─────────────────────────────────────────────────────────────
class _Stage:
    """A grid that nobody sees.  only: a panel of the real one; None: all of them, arranged as there
    longest: the longest side of a picture of one panel, in pixels"""

    def __init__(self, win, only=None, longest=_ON_SLIDES, tags=False, marks=True):
        real = win.viewer_grid
        self.grid = grid = type(real)(win)
        sync = grid.sync_manager = type(real.sync_manager)()
        for p in grid.panels:
            p.setup_sync(sync)
        grid.hide_diagnosis(real.hiding)
        self.ratio = grid.devicePixelRatioF()
        if only is None:
            grid.set_layout(real._mode)
            grid._image_offset_x, grid._image_offset_y = real._image_offset_x, real._image_offset_y
            grid.resize(real.size())
            shown = real.panels
        else:
            grid.resize(*[round(longest / self.ratio)] * 2)
            shown = [only]
        for p, from_ in zip(grid.panels, shown):
            p.setMinimumSize(1, 1)
            p.covered = from_.covered
            p.show_tags, p.show_annotations, p.at_once = tags, marks, True
            p._clip_bar.capture(True)
        grid._relayout_panels()
        for p, from_ in zip(grid.panels, shown):
            if from_.series:
                p.adopt({**from_.view(), 'playing': False}, same_size=only is None, as_seen=True)
        if only is None:
            sync.link_again(real.sync_manager.links())
            grid._activate(grid.panels[real.panels.index(real.active_panel)])
            grid.show_lines(real.lines)
        self.panel = grid.active_panel or grid.panels[0]
        for p in grid.panels:
            p._active = False                   # (only its frame: the lines go by the active panel)
        self.whole = only is None

    def close(self):
        for p in self.grid.panels:
            p.clear()
        self.grid.hide()
        self.grid.deleteLater()

    def go(self, idx):
        """To an image of the active panel; those that are linked with it go along."""
        pool = pool_of(self.panel)
        if self.panel.idx in pool and idx in pool:
            self.panel._navigate_slice(pool.index(idx) - pool.index(self.panel.idx))
        else:
            self.panel.bring(idx)

    def picture(self, panel=None):
        """-> QImage of the grid, or of what the image in one panel fills.  Unreadable if there is one"""
        _look_at(self.grid.panels)
        one = panel or (None if self.whole else self.panel)
        pix = (one or self.grid).grab()
        box = one.letterbox() if one is not None else None
        if box is not None:
            k = pix.devicePixelRatio()
            box = QRect(round(box.x() * k), round(box.y() * k), max(1, round(box.width() * k)),
                        max(1, round(box.height() * k))).intersected(pix.rect())
        else:
            box = pix.rect()
        image = QImage(box.size(), QImage.Format.Format_RGB888)
        image.fill(Qt.GlobalColor.black)        # as behind the panels, which let it through
        pix.setDevicePixelRatio(1.0)
        painter = QPainter(image)
        painter.drawPixmap(-box.x(), -box.y(), pix)
        painter.end()
        return image


def _on_black(image, size):
    """An image of exactly this size; made smaller if it is not that already."""
    width, height = size
    if abs(image.width() - width) > 2 or abs(image.height() - height) > 2:
        image = image.scaled(QSize(width, height), Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    out = QImage(width, height, QImage.Format.Format_RGB888)
    out.fill(Qt.GlobalColor.black)
    painter = QPainter(out)
    painter.drawImage((width - image.width()) // 2, (height - image.height()) // 2, image)
    painter.end()
    return out


def _pixels(image):
    rows = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(
        image.height(), image.bytesPerLine())
    return rows[:, :3 * image.width()].reshape(image.height(), image.width(), 3)


def _png(image):
    if image.allGray():
        image = image.convertToFormat(QImage.Format.Format_Grayscale8)
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(out, 'PNG')
    return bytes(out.data())


# ─────────────────────────────────────────────────────────────
#  A movie in the making
# ─────────────────────────────────────────────────────────────
class _Cancelled(Exception):
    pass


class _Encoder(threading.Thread):
    """Writes the frames that are put into .frames, until .whole is set and there are no more."""

    def __init__(self, path, size, rate, get_executor, was):
        super().__init__(name='movie-encoder', daemon=True)
        self.frames = queue.Queue(6)
        self.whole = threading.Event()
        self.stop = threading.Event()
        self.error = None
        self.left = ''                  # see hv_movie: what could not be taken away again
        self.path = path                # what it is called, once it is there
        self._kept, self._deciding = False, threading.Lock()
        self._job, self._was = (path, size, rate), was
        self._get_executor = get_executor

    def cancel(self):
        """-> whether it was in time: no file is left, and one that was there stays as it was"""
        with self._deciding:
            self.stop.set()
            return not self._kept

    def _keep(self):
        """All is written.  From here on it is too late to cancel."""
        with self._deciding:
            if self.stop.is_set():
                raise _Cancelled
            self._kept = True

    def run(self):
        try:
            with hv_movie.open_movie(*self._job, was=self._was, keep=self._keep) as movie:
                (self._packed if isinstance(movie, hv_movie.Gif) else self._plain)(movie)
                if self.stop.is_set():
                    raise _Cancelled
            self.path = movie.path
        except _Cancelled as exc:
            self.left = exc.left
        except Exception as exc:
            self.error, self.left = exc, getattr(exc, 'left', '')
            self.stop.set()

    def _next(self):
        while not self.stop.is_set():
            last = self.whole.is_set()          # (before looking: what was put before it is there)
            try:
                return self.frames.get(timeout=0 if last else 0.1)
            except queue.Empty:
                if last:
                    break
        return None

    def _plain(self, movie):
        while (frame := self._next()) is not None:
            movie.add(frame)

    def _packed(self, movie):
        """Compressing takes longest in a GIF, and does not let the window have a turn: the workers do it."""
        under_way, ended = deque(), False
        while under_way or not ended:
            while not ended and len(under_way) < 8:
                frame = self._next()
                if frame is None:
                    ended = True
                else:
                    under_way.append((frame, self._submit(frame)))
            if self.stop.is_set():
                return
            if under_way:
                frame, job = under_way.popleft()
                try:
                    data = job.result() if job is not None else hv_movie.gif_frame(frame)
                except Exception:               # the workers are gone
                    self._get_executor = None
                    data = hv_movie.gif_frame(frame)
                movie.add_packed(data)

    def _submit(self, frame):
        try:
            return self._get_executor().submit(hv_movie.gif_frame, frame) if self._get_executor else None
        except Exception:
            self._get_executor = None
            return None


class _Making(QObject):
    """Makes a movie, a frame each time the window has nothing else to do.  was: see give_name()
    done(error or None, stopped, what the file is called, what could not be taken away)"""

    def __init__(self, stage, positions, path, was, longest, rate, get_executor, tr, win, done):
        super().__init__(win)
        self._stage, self._positions, self._done = stage, positions, done
        self._at, self.size = 0, None
        self._job = path, rate, get_executor
        self._was, self._longest = was, longest
        self._encoder = None
        self._dialog = QProgressDialog(tr('save_making'), tr('save_cancel'), 0, len(positions), win)
        self._dialog.setWindowTitle(tr('movie_title'))
        self._dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self._dialog.setMinimumDuration(0)
        self._dialog.setAutoClose(False)
        self._dialog.setAutoReset(False)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._step)
        self._timer.start(0)

    def _step(self):
        wait = 0
        try:
            if self._dialog.wasCanceled():
                self._end(None, True)
                return
            if self._encoder is not None and self._encoder.stop.is_set():
                self._end(self._encoder.error, False)
                return
            if self._encoder is not None and self._encoder.frames.full():
                wait = 10
            elif self._at < len(self._positions):
                self._stage.go(self._positions[self._at])
                image = self._stage.picture()
                if self._encoder is None:
                    path, rate, get_executor = self._job
                    self.size = hv_movie.frame_size(image.width(), image.height(), self._longest)
                    self._encoder = _Encoder(path, self.size, rate, get_executor, self._was)
                    self._encoder.start()
                self._encoder.frames.put_nowait(_pixels(_on_black(image, self.size)))    # (it is not full)
                self._at += 1
                self._dialog.setValue(self._at)
                if self._at == len(self._positions):
                    self._encoder.whole.set()
            elif self._encoder.is_alive():
                wait = 20
            else:
                self._end(self._encoder.error, False)
                return
        except Exception as exc:
            self._end(exc, False)
            return
        self._timer.start(wait)

    def _end(self, error, stopped):
        path, left = self._job[0], ''
        if self._encoder is not None:
            in_time = self._encoder.cancel()
            self._encoder.join()                # the file is there, or gone
            stopped = stopped and in_time
            error, path, left = error or self._encoder.error, self._encoder.path, self._encoder.left
        self._stage.close()
        self._dialog.hide()
        self._dialog.deleteLater()
        self._done(None if stopped else error, stopped, path, left)
        self.deleteLater()


# ─────────────────────────────────────────────────────────────
#  What the user is asked
# ─────────────────────────────────────────────────────────────
class _Asking(QDialog):
    def __init__(self, tr, title, win):
        super().__init__(win)
        self._tr = tr
        self.setWindowTitle(tr(title))
        self.form = QFormLayout()
        self.form.setVerticalSpacing(10)
        self.tags = QCheckBox(tr('save_tags'))
        self.marks = QCheckBox(tr('save_marks'))
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#e0a040;")
        self.buttons = QDialogButtonBox()
        self.ok = self.buttons.addButton(tr('save_button'), QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.addButton(tr('save_cancel'), QDialogButtonBox.ButtonRole.RejectRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.ok.setDefault(True)
        box = QVBoxLayout(self)
        box.setSpacing(12)
        box.addStrut(440)               # (a minimum width of the dialog itself would let the texts be cut)
        box.addLayout(self.form)
        for w in (self.tags, self.marks, self.hint, self.buttons):
            box.addWidget(w)

    def choices(self, *buttons):
        """Radio buttons below each other -> a layout"""
        group, box = QButtonGroup(self), QVBoxLayout()
        box.setSpacing(4)
        for b in buttons:
            group.addButton(b)
            box.addWidget(b)
        return box


class MovieDialog(_Asking):
    _MOST = 60.0                # images per second

    def __init__(self, tr, win, last):
        super().__init__(tr, 'movie_title', win)
        panel = win.viewer_grid.active_panel
        self._pool = pool_of(panel)
        clip = panel.clip_range() is not None
        self.active, self.whole = QRadioButton(tr('movie_active')), QRadioButton(tr('movie_whole'))
        several = len([p for p in win.viewer_grid.panels if p.series]) > 1
        self.whole.setVisible(several)
        (self.whole if several and last.get('whole') else self.active).setChecked(True)
        self.form.addRow(tr('movie_what'), self.choices(self.active, self.whole))
        self.first, self.last = QSpinBox(), QSpinBox()
        for box in self.first, self.last:
            box.setRange(1, len(self._pool))
            box.setMinimumWidth(90)
        self.last.setValue(len(self._pool))
        row = QHBoxLayout()
        row.addWidget(self.first)
        row.addWidget(QLabel("–"))
        row.addWidget(self.last)
        row.addStretch(1)
        self.form.addRow(tr('movie_from'), row)
        self.rate = QDoubleSpinBox()
        self.rate.setRange(0.5, self._MOST)
        self.rate.setDecimals(1)
        self.rate.setSuffix(tr('movie_rate'))
        self.rate.setValue(panel.player._rate() if clip else last.get('rate', 10.0))
        self._clip = clip
        self.form.addRow(tr('movie_speed'), self.rate)
        self.back = QCheckBox(tr('movie_back'))
        self.back.setChecked(not clip and last.get('back', False))
        self.form.addRow('', self.back)
        self.mp4, self.gif = QRadioButton(tr('movie_mp4')), QRadioButton(tr('movie_gif'))
        self.mp4.setEnabled(hv_movie.can_mp4())
        (self.gif if last.get('gif') or not hv_movie.can_mp4() else self.mp4).setChecked(True)
        self.form.addRow(tr('movie_kind'), self.choices(self.mp4, self.gif))
        self.size_ = QComboBox()
        for n in _SIZES:
            self.size_.addItem(f"{n} px", n)
        self.size_.setCurrentIndex(_SIZES.index(last.get('size') or (640 if self.gif.isChecked() else 1280)))
        self.gif.toggled.connect(lambda on: self.size_.setCurrentIndex(_SIZES.index(640 if on else 1280)))
        self._wanted = self.rate.value()
        self.gif.toggled.connect(self._limit)
        self._limit(self.gif.isChecked())
        self.form.addRow(tr('movie_size'), self.size_)
        self.sum = QLabel()
        self.form.addRow('', self.sum)
        self.marks.setChecked(panel.show_annotations)
        self.hint.setText(tr('save_burned'))
        self._burned = {i for i in self._pool if _has_text_in_it([panel.series[i]])}
        # (which images of the others are seen depends on how they go along: any)
        self._beside = any(_has_text_in_it(p.series) for p in win.viewer_grid.panels if p.series and p is not panel)
        for changed in (self.first.valueChanged, self.last.valueChanged, self.rate.valueChanged, self.back.toggled,
                        self.whole.toggled):
            changed.connect(self._add_up)
        self._add_up()

    def _limit(self, gif):
        """A GIF cannot be faster than that."""
        if gif:
            self._wanted = self.rate.value()
            self.rate.setMaximum(hv_movie.GIF_MOST)
        else:
            self.rate.setMaximum(self._MOST)
            if self.rate.value() == hv_movie.GIF_MOST < self._wanted:
                self.rate.setValue(self._wanted)

    def positions(self):
        """The images in the order in which they come."""
        a, b = self.first.value() - 1, self.last.value() - 1
        way = self._pool[a:b + 1] if a <= b else self._pool[b:a + 1][::-1]
        return way + way[-2:0:-1] if self.back.isChecked() else way

    def _add_up(self):
        positions = self.positions()
        n = len(positions)
        self.hint.setVisible(not self._burned.isdisjoint(positions) or self.whole.isChecked() and self._beside)
        self.sum.setText(self._tr('movie_sum').format(n=f"{n:,}", s=f"{n / self.rate.value():.1f}"))

    def remember(self, last):
        last.update(whole=self.whole.isChecked(), gif=self.gif.isChecked(), size=self.size_.currentData(),
                    **({} if self._clip else {'rate': self.rate.value(), 'back': self.back.isChecked()}))


class SlidesDialog(_Asking):
    PER = 1, 2, 4, 6, 9

    def __init__(self, tr, win, keys, last):
        super().__init__(tr, 'slides_title', win)
        grid = win.viewer_grid
        shown = [p for p in grid.panels if p.series]
        self.keys = QRadioButton(tr('slides_keys').format(n=keys))
        self.whole, self.active = QRadioButton(tr('slides_whole')), QRadioButton(tr('movie_active'))
        self.keys.setEnabled(keys > 0)
        self.whole.setVisible(len(shown) > 1)
        (self.keys if keys else self.whole if len(shown) > 1 else self.active).setChecked(True)
        self.form.addRow(tr('movie_what'), self.choices(self.keys, self.whole, self.active))
        self.per = QComboBox()
        for n in self.PER:
            self.per.addItem(str(n), n)
        self.per.setCurrentIndex(self.PER.index(last.get('per', 1)))
        self.per.setEnabled(self.keys.isChecked())
        self.keys.toggled.connect(self.per.setEnabled)
        self.form.addRow(tr('slides_per'), self.per)
        hint = QLabel(tr('slides_hint'))
        hint.setWordWrap(True)
        self.form.addRow(hint)
        self.marks.setChecked(grid.active_panel.show_annotations)
        self.hint.setText(tr('save_burned'))
        what = ((self.keys, win.marks.key_images(win._session.images())), (self.whole, [p.series[p.idx] for p in shown]),
                (self.active, [grid.active_panel.series[grid.active_panel.idx]]))
        for button, images in what:
            burned = _has_text_in_it(images)
            button.toggled.connect(lambda on, burned=burned: on and self.hint.setVisible(burned))
            if button.isChecked():
                self.hint.setVisible(burned)

    def remember(self, last):
        last['per'] = self.per.currentData()


class Saver(QObject):
    """The two items of the File menu."""

    def __init__(self, win, tr, get_executor):
        super().__init__(win)
        self.win, self._tr, self._get_executor = win, tr, get_executor
        self._last_movie, self._last_slides = {}, {}        # what was chosen, until the program ends
        self.making = None

    def _panel(self):
        p = self.win.viewer_grid.active_panel
        if p is None or not p.series:
            self.win.statusBar().showMessage(self._tr('tool_no_image'), 5000)
            return None
        return p

    def _ask_path(self, title, name, what, ending):
        """-> (path, there_now() of the file that the user agreed to replace, or None), or None: no name.
        The question is ours and not that of the dialog: nobody would know what was there when that
        was answered.  Here it is noted first, and what the answer is about."""
        path = name + ending
        while True:
            path, _kind = QFileDialog.getSaveFileName(
                self.win, self._tr(title), path, f"{what} (*{ending})", options=QFileDialog.Option.DontConfirmOverwrite)
            if not path:
                return None
            if not path.lower().endswith(ending):
                path += ending
            was = there_now(path)
            if was is None or QMessageBox.question(
                    self.win, self._tr(title), self._tr('save_replace').format(name=os.path.basename(path)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                return path, was

    def _not_saved(self, path, left):
        """What the status bar had of the one before is not about this one."""
        self.win.statusBar().showMessage(self._tr('save_remains' if left else 'save_none').format(path=left or path))
        if left:
            QMessageBox.warning(self.win, self._tr('dlg_error_title'), self._tr('save_left').format(path=left))

    def _failed(self, path, error):
        no_encoder = isinstance(error, hv_movie.CannotWrite) and error.args[0] == 'no_encoder'
        why = getattr(error, 'strerror', None) or str(error) or type(error).__name__
        QMessageBox.warning(self.win, self._tr('dlg_error_title'), self._tr('movie_no_encoder') if no_encoder else
                            self._tr('save_unreadable').format(image=error) if isinstance(error, Unreadable) else
                            self._tr('save_failed').format(path=path, error=why))

    def _saved(self, title, path, wanted):
        self.win.statusBar().showMessage(self._tr('status_saved').format(path=path))
        if path != str(wanted):
            QMessageBox.information(self.win, self._tr(title), self._tr('save_beside').format(path=path))

    def save_movie(self):
        panel = self._panel()
        if panel is None or self.making is not None:
            return
        panel.player.hold('movie')              # (the image in the dialog stays the one that is seen)
        try:
            ask = MovieDialog(self._tr, self.win, self._last_movie)
            chosen = ask.exec() == QDialog.DialogCode.Accepted
            gif = ask.gif.isChecked()
            named = chosen and self._ask_path('movie_title', 'movie', *(('GIF', '.gif') if gif else ('MP4', '.mp4')))
            if named:
                ask.remember(self._last_movie)
                self.make(named[0], ask.positions(), ask.rate.value(), ask.size_.currentData(), ask.whole.isChecked(),
                          ask.tags.isChecked(), ask.marks.isChecked(), was=named[1])
            ask.deleteLater()
        finally:
            panel.player.release('movie')

    def make(self, path, positions, rate, longest, whole=False, tags=False, marks=True, was=()):
        """Write a movie; the window can be used again when it is there.
        was: there_now() of what may be replaced, None: nothing was there; else what there is now"""
        was = there_now(path) if was == () else was     # (at once: to make the stage ready can take long)
        self.win.statusBar().clearMessage()     # of the one before
        stage = _Stage(self.win, None if whole else self.win.viewer_grid.active_panel, longest, tags, marks)
        self.making = _Making(stage, positions, path, was, longest, rate, self._get_executor, self._tr, self.win,
                              lambda *how: self._made(path, *how))

    def _made(self, path, error, stopped, called, left):
        self.making = None
        if error is None and not stopped:
            self._saved('movie_title', called, path)
        elif error is None and not left:
            self.win.statusBar().showMessage(self._tr('save_stopped'))
        else:
            if error is not None:
                self._failed(path, error)
            self._not_saved(path, left)

    def save_slides(self):
        panel = self._panel()
        if panel is None:
            return
        keys = self.win.marks.key_images(self.win._session.images())
        ask = SlidesDialog(self._tr, self.win, len(keys), self._last_slides)
        if ask.exec() == QDialog.DialogCode.Accepted:
            named = self._ask_path('slides_title', 'images', 'PowerPoint', '.pptx')
            if named:
                ask.remember(self._last_slides)
                what = 'keys' if ask.keys.isChecked() else 'whole' if ask.whole.isChecked() else 'active'
                self.write_slides(named[0], what, ask.per.currentData(), ask.tags.isChecked(), ask.marks.isChecked(),
                                  was=named[1])
        ask.deleteLater()

    def write_slides(self, path, what, per=1, tags=False, marks=True, was=()):
        """what: 'keys', 'whole' or 'active'; was: as for make() -> whether the file is there"""
        was = there_now(path) if was == () else was
        self.win.statusBar().clearMessage()     # of the one before
        self.win.setCursor(Qt.CursorShape.WaitCursor)
        try:
            called = hv_pptx.write(path, self._slides(what, per, tags, marks), was)
        except Exception as exc:
            self._failed(path, exc)
            self._not_saved(path, getattr(exc, 'left', ''))
            return False
        finally:
            self.win.unsetCursor()
        self._saved('slides_title', called, path)
        return True

    def _slides(self, what, per, tags, marks):
        grid = self.win.viewer_grid

        def placed(image, room):
            return hv_pptx.Picture(_png(image), *hv_pptx.fit((image.width(), image.height()), room))
        if what != 'keys':
            # Every panel by itself, where it is on the screen: on the slide each can be moved.
            shown = [p for p in grid.children() if p in grid.panels and p.series
                     ] if what == 'whole' else [grid.active_panel]
            _look_at(shown)
            boxes = [p.letterbox().translated(p.pos()) for p in shown]
            all_ = boxes[0]
            for box in boxes[1:]:
                all_ = all_.united(box)
            x, y, w, h = hv_pptx.fit((all_.width(), all_.height()), hv_pptx.ROOM)
            k, slide = w / all_.width(), []
            for p, box in zip(shown, boxes):
                room = x + (box.x() - all_.x()) * k, y + (box.y() - all_.y()) * k, box.width() * k, box.height() * k
                stage = _Stage(self.win, p, _ON_SLIDES, tags, marks)
                try:
                    slide.append(placed(stage.picture(), room))
                finally:
                    stage.close()
            return [slide]
        images = self.win.marks.key_images(self.win._session.images())
        stage = _Stage(self.win, grid.active_panel, _ON_SLIDES, tags, marks)
        try:
            stage.panel.load_series(images, start_idx=0, keys=stage.panel.view())
            pictures = []
            for i in range(len(images)):
                stage.panel.bring(i)
                pictures.append(stage.picture())
        finally:
            stage.close()
        return [[placed(image, room) for image, room in zip(pictures[i:i + per], hv_pptx.places(per))]
                for i in range(0, len(pictures), per)]
