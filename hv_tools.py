"""What the viewer offers for the image in the active panel, beyond paging and drawing:
which way up it is, its window, reference lines, and the window with the DICOM tags.

Runs in the viewer process only.  The words on the screen are in STRINGS, in the
languages of dicom_viewer, which takes them in with its own; menus and buttons are in
English like the others there.
"""

from PyQt6 import sip
from PyQt6.QtCore import QAbstractTableModel, QLocale, QModelIndex, QObject, QPoint, QSize, Qt, QTimer
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit, QTableView, QVBoxLayout)

import hv_look
from hv_dicom import _dicom_text, image_key

# key: Korean, English, Spanish, Japanese, Chinese
_TEXTS = {
    'not_for_diagnosis': (
        "의료기기가 아닙니다. 교육과 연구, 발표 자료용이며 진단에 쓰지 마세요.",
        "Not a medical device. For teaching, research and presentations; do not use it for diagnosis.",
        "No es un producto sanitario. Para docencia, investigación y presentaciones; no lo use para diagnosticar.",
        "医療機器ではありません。教育・研究・発表用であり、診断には使用しないでください。",
        "本软件不是医疗器械，仅供教学、科研和演示使用，请勿用于诊断。"),
    'cross_left_out': (
        "이 자리를 표시하지 않은 패널 {n}개: 다른 환자이거나 좌표가 이어지지 않거나, 그 시리즈가 찍지 않은 자리입니다",
        "Not marked in {n} panel(s): another patient, other coordinates, or outside what the series shows",
        "Sin marcar en {n} panel(es): otro paciente, otras coordenadas o fuera de lo que muestra la serie",
        "{n}個のパネルには表示していません: 別の患者、座標がつながらない、またはそのシリーズの撮影範囲外です",
        "{n} 个面板未标记：其他患者、坐标不相通，或该序列未扫描到此处"),
    'mark_angle': (
        "각도: 끌어서 한 변을 긋고 둘째 변을 긋습니다. 세 점을 차례로 클릭해도 됩니다. 우클릭 = 한 점 물리기, Esc = 그만두기",
        "Angle: drag one side, then the other, or click the three points. Right-click = take a point back, Esc = give up",
        "Ángulo: arrastre un lado y luego el otro, o haga clic en los tres puntos. Clic derecho = quitar un punto, Esc = cancelar",
        "角度: 一辺をドラッグし、続けてもう一辺を。3 点を順にクリックしても可。右クリック = 1 点戻す、Esc = 中止",
        "角度：先拖出一条边，再拖出另一条边，或依次单击三个点。右键 = 退回一点，Esc = 放弃"),
    'tool_no_image': (
        "활성 패널에 영상이 없습니다", "There is no image in the active panel", "No hay imagen en el panel activo",
        "アクティブパネルに画像がありません", "活动面板中没有图像"),
    'tool_ct_only': (
        "이 프리셋은 HU로 된 값이라 CT 영상에만 씁니다", "These presets are in HU: for CT images only",
        "Estos valores están en HU: solo para imágenes de TC", "このプリセットは HU の値なので CT 画像だけに使えます",
        "这些预设以 HU 为单位，仅用于 CT 图像"),
    'tool_no_window': (
        "컬러 영상에는 W/L을 쓰지 않습니다", "Colour images are shown as they are, without a W/L",
        "Las imágenes en color se muestran tal cual, sin W/L", "カラー画像には W/L を使いません", "彩色图像不使用 W/L"),
    'tool_lines_on': (
        "기준선 켜짐: 활성 패널의 단면이 다른 패널의 영상을 지나는 자리입니다",
        "Reference lines on: where the slice in the active panel crosses the images in the others",
        "Líneas de referencia: dónde el corte del panel activo cruza las imágenes de los demás",
        "リファレンスライン表示: アクティブパネルの断面が他のパネルの画像を横切る位置",
        "参考线已开启：活动面板的层面与其他面板图像相交的位置"),
    'tool_lines_off': (
        "기준선 꺼짐", "Reference lines off", "Líneas de referencia desactivadas", "リファレンスライン非表示", "参考线已关闭"),
    'tool_from_file': (
        "파일에 적힌 값", "From the file", "Del archivo", "ファイルの値", "文件中的值"),
    'tool_wl_title': ("W/L 값 넣기", "W/L values", "Valores W/L", "W/L の値を入力", "输入 W/L 值"),
    'tool_level': ("WL (밝기)", "WL (level)", "WL (nivel)", "WL (レベル)", "WL（窗位）"),
    'tool_width': ("WW (대비)", "WW (width)", "WW (ancho)", "WW (幅)", "WW（窗宽）"),
    'compare_menu': ("이 탭과 비교", "Compare with", "Comparar con", "比較するタブ", "与此标签页比较"),
    'compare_none': (
        "비교할 다른 탭이 없습니다", "No other tab to compare with", "No hay otra pestaña para comparar",
        "比較できる他のタブがありません", "没有可比较的其他标签页"),
    'compare_same': (
        "같은 검사입니다. 다른 검사를 고르세요", "That is the same study; choose another one",
        "Es el mismo estudio; elija otro", "同じ検査です。別の検査を選んでください", "这是同一检查，请选择另一个"),
    'compare_done': (
        "두 검사를 묶어 함께 넘깁니다. 높이가 다르면 Shift+휠로 한쪽만 맞추세요. ▶ = 다음 짝",
        "The two are linked and scroll together. If the heights differ, move one with Shift+wheel. ▶ = next pair",
        "Los dos están enlazados y se desplazan juntos. Si difieren en altura, mueva uno con Mayús+rueda. ▶ = par siguiente",
        "2 つの検査は同期して動きます。高さが違うときは Shift+ホイールで片方だけ合わせてください。▶ = 次の組",
        "两个检查已同步翻动。高度不同时，用 Shift+滚轮只移动其中一个。▶ = 下一组"),
    'compare_alone': (
        "짝이 되는 시리즈가 다른 검사에 없습니다", "The other study has no series that goes with it",
        "El otro estudio no tiene una serie equivalente", "もう一方の検査には対応するシリーズがありません",
        "另一检查中没有对应的序列"),
    'compare_unread': (
        "두 검사 가운데 하나를 읽지 못해 나란히 놓을 수 없습니다.",
        "One of the two studies cannot be read, so there is nothing to compare.",
        "No se puede leer uno de los dos estudios; no hay nada que comparar.",
        "2 つの検査の一方を読めないため、並べて表示できません。", "两个检查中有一个无法读取，因此无法比较。"),
    'compare_others': (
        "환자가 다른 두 검사입니다", "These two are of different patients", "Son de pacientes distintos",
        "2 つの検査は別の患者のものです", "这两个检查属于不同患者"),
    'files_lost': (
        "읽지 못한 파일 {n}개가 빠졌습니다", "{n} file(s) could not be read and are left out",
        "{n} archivo(s) no se pudieron leer y faltan", "読めなかったファイル {n} 個は表示されていません",
        "有 {n} 个文件无法读取，未显示"),
    'tags_title': ("DICOM 태그", "DICOM tags", "Etiquetas DICOM", "DICOM タグ", "DICOM 标签"),
    'tags_search': (
        "찾기: 태그, 이름, 값", "Find: tag, name or value", "Buscar: etiqueta, nombre o valor",
        "検索: タグ、名前、値", "查找：标签、名称或值"),
    'tags_head': (
        "태그|이름|VR|값", "Tag|Name|VR|Value", "Etiqueta|Nombre|VR|Valor", "タグ|名前|VR|値", "标签|名称|VR|值"),
    'tags_hint': (
        "활성 패널의 영상을 따라갑니다. 고른 줄은 Ctrl+C로 복사합니다. 환자 정보가 들어 있습니다.",
        "Follows the image in the active panel. Ctrl+C copies the lines chosen. It has the patient's details in it.",
        "Sigue la imagen del panel activo. Ctrl+C copia las líneas elegidas. Contiene datos del paciente.",
        "アクティブパネルの画像に追従します。選んだ行は Ctrl+C でコピー。患者情報が含まれます。",
        "跟随活动面板的图像。Ctrl+C 复制所选行。其中含有患者信息。"),
    'tags_hidden': (
        "진단을 가린 검사에서는 태그를 보여 주지 않습니다", "Not shown for a study whose diagnosis is hidden",
        "No se muestran en un estudio con el diagnóstico oculto", "診断を隠した検査ではタグを表示しません",
        "已隐藏诊断的检查不显示标签"),
    'tags_more': ("… 그 밖에 {n}개", "… {n} more", "… {n} más", "… ほか {n} 件", "… 另有 {n} 项"),
}
LANGUAGES = 'ko', 'en', 'es', 'ja', 'zh'
STRINGS = {lang: {key: texts[i] for key, texts in _TEXTS.items()} for i, lang in enumerate(LANGUAGES)}


class Tools(QObject):
    """The menu "Image", and what it does to the panel that is active in the main window."""

    def __init__(self, win, tr):
        super().__init__(win)
        self.win, self._tr = win, tr
        self._tags = None                       # TagWindow, once it was asked for
        self.menu = menu = win.menuBar().addMenu("Image")
        act = win._act
        act(menu, "Rotate Right", ".", lambda: self._turn(lambda t: hv_look.rotated(t)))
        act(menu, "Rotate Left", ",", lambda: self._turn(lambda t: hv_look.rotated(t, 3)))
        act(menu, "Flip Left-Right", "H", lambda: self._turn(lambda t: hv_look.mirrored(t)))
        act(menu, "Flip Top-Bottom", "V", lambda: self._turn(lambda t: hv_look.mirrored(t, upside_down=True)))
        act(menu, "Original Orientation", "", lambda: self._turn(lambda t: hv_look.AS_IT_IS))
        menu.addSeparator()
        act(menu, "Invert Black / White", "I", self._invert)
        self.windows = menu.addMenu("W/L Presets")
        for i, (name, level, width) in enumerate(hv_look.PRESETS, 1):
            act(self.windows, f"CT {name}   ({level} / {width})", str(i),
                lambda _on=False, window=(level, width): self._preset(window))
        self.windows.addSeparator()
        act(self.windows, "W/L Values...", "Ctrl+L", self.ask_window)
        self._own = [self.windows.addSeparator()]       # those of the file come after it
        self.windows.aboutToShow.connect(self._list_own)
        menu.addSeparator()
        self.lines = act(menu, "Reference Lines", "L", self._toggle_lines)
        self.lines.setCheckable(True)
        menu.addSeparator()
        act(menu, "DICOM Tags...", "Ctrl+D", self.show_tags)

    def panel(self):
        """The active one, if it shows something; otherwise the user is told."""
        p = self.win.viewer_grid.active_panel
        if p is None or not p.series:
            self._tell('tool_no_image')
            return None
        return p

    def _tell(self, key):
        self.win.statusBar().showMessage(self._tr(key), 5000)

    # Which way up
    def _turn(self, change):
        p = self.panel()
        if p is not None:
            p.turn_to(change(p.turn))

    def _invert(self):
        p = self.panel()
        if p is not None:
            p.invert()

    # Windows
    def _windowed_panel(self):
        p = self.panel()
        if p is not None and not p._window_applies():
            self._tell('tool_no_window')
            return None
        return p

    def _preset(self, window):
        p = self._windowed_panel()
        if p is not None and not hv_look.is_ct(p._get_ds()):
            self._tell('tool_ct_only')
        elif p is not None:
            p.set_window(*window)

    def _list_own(self):
        """What the file of this image suggests: a CT often has one for soft tissue and one for bone."""
        for action in self._own[1:]:
            self.windows.removeAction(action)
            action.deleteLater()
        del self._own[1:]
        p = None if self.win.shows_library() else self.win.viewer_grid.active_panel
        own = hv_look.header_windows(p._get_ds()) if p is not None and p.series and p._window_applies() else ()
        for name, level, width in own:
            text = '%s / %s' % hv_look.text_of(level, width)
            action = QAction(f"{name or self._tr('tool_from_file')}   ({text})", self.windows)
            action.triggered.connect(lambda _on=False, window=(level, width): self._own_window(window))
            self.windows.addAction(action)
            self._own.append(action)

    def _own_window(self, window):
        p = self._windowed_panel()
        if p is not None:
            p.set_window(*window)

    def ask_window(self):
        p = self._windowed_panel()
        if p is not None:
            WindowDialog(self._tr, p, self.win).open()

    # Reference lines: in all tabs, as the other things that are switched on
    def _toggle_lines(self):
        on = self.lines.isChecked()
        for session in self.win._sessions:
            session.grid.show_lines(on)
        self._tell('tool_lines_on' if on else 'tool_lines_off')

    def retranslate(self):
        if self._tags is not None:
            self._tags.retranslate()

    def show_tags(self):
        if self._tags is None:
            self._tags = TagWindow(self._tr, self.win)
            self._tags.stand_aside(self.win.viewer_grid)
        self._tags.show()
        self._tags.raise_()
        self._tags.activateWindow()

    def popup(self, menu, action):
        """Show a menu below the button that an action has on the toolbar."""
        for bar in self.win._dynamic_toolbars:
            button = bar.widgetForAction(action)
            if button is not None:
                menu.popup(button.mapToGlobal(QPoint(0, button.height())))
                return
        menu.popup(self.win.mapToGlobal(QPoint(0, 0)))


class WindowDialog(QDialog):
    """Two numbers, which the panel goes by while they are typed."""

    def __init__(self, tr, panel, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('tool_wl_title'))
        self._panel = panel
        # (those that go with it have windows of their own)
        self._before = [(p, p.series, p.wl, p.ww) for p in getattr(panel.parentWidget(), 'panels', [panel]) if p.series]
        step = hv_look.drag_step(panel.initial_ww or panel.ww, hv_look.is_ct(panel._get_ds()))
        digits = len(hv_look.text_of(panel.wl, min(panel.ww, panel.initial_ww or panel.ww))[0].partition('.')[2])
        form = QFormLayout()
        self.level, self.width_ = QDoubleSpinBox(), QDoubleSpinBox()
        for box, key, value in (self.level, 'tool_level', panel.wl), (self.width_, 'tool_width', panel.ww):
            box.setLocale(QLocale.c())                  # a point, as on the image
            box.setDecimals(digits)
            box.setRange(-1e7, 1e7)
            box.setSingleStep(step * 10)
            box.setValue(value)
            box.setMinimumWidth(160)
            form.addRow(tr(key), box)
        self.width_.setMinimum(max(hv_look.narrowest(panel.initial_ww or 1.0), 10.0 ** -digits))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        box.addLayout(form)
        box.addWidget(buttons)
        for spin in (self.level, self.width_):
            spin.valueChanged.connect(self._show)
        self.level.selectAll()
        self.rejected.connect(self._put_back)

    def _put_back(self):
        for panel, series, level, width in self._before:
            if not sip.isdeleted(panel) and panel.series is series and (panel.wl, panel.ww) != (level, width):
                panel.sync_set_wl(level, width)

    def _show(self):
        self._panel.set_window(self.level.value(), self.width_.value())


# ─────────────────────────────────────────────────────────────
#  Tags
# ─────────────────────────────────────────────────────────────
_LONGEST = 400              # characters of a value
_ITEMS = 100                # of a sequence
_TEXT_VRS = frozenset(('PN', 'LO', 'SH', 'LT', 'ST', 'UT', 'UC'))


def _value_of(element):
    """-> a tag's value as text, or how long it is if it is not for reading."""
    value = element.value
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).rstrip(b'\0 ')
        if element.VR == 'UN' and text and all(32 <= c < 127 for c in text):
            return text.decode('ascii')[:_LONGEST]
        return f"{len(value):,} bytes"
    if value is None:
        return ''
    many = hasattr(value, '__iter__') and not isinstance(value, str) and element.VR != 'PN' or (
        element.VR == 'PN' and element.VM > 1)
    parts = list(value) if many else [value]
    text = '\\'.join(map(_dicom_text if element.VR in _TEXT_VRS else str, parts[:_LONGEST // 2]))
    return text[:_LONGEST] + ' …' if len(text) > _LONGEST or len(parts) > _LONGEST // 2 else text


def tag_rows(ds, more='… {n}'):
    """All that the header of an image says: [(depth, tag, name, VR, value)].  Of what a
    multi-frame file has for each of its frames only that of this one."""
    frame, ds = getattr(ds, 'frame', None), getattr(ds, 'ds', ds)        # (hv_dicom.Frame)
    rows = []

    def walk(items, depth):
        for tag in items.keys():
            try:
                element = items[tag]
                where, name, vr = f"({element.tag.group:04X},{element.tag.element:04X})", element.name, element.VR
                if vr != 'SQ':
                    rows.append((depth, where, name, vr, _value_of(element)))
                    continue
                inner = list(element.value)
                rows.append((depth, where, name, vr, f"{len(inner):,}"))
                shown = list(enumerate(inner))[:_ITEMS]
                if element.keyword == 'PerFrameFunctionalGroupsSequence' and frame is not None:
                    shown = [(frame, inner[frame])] if frame < len(inner) else []
                for i, item in shown:
                    rows.append((depth + 1, '', f"#{i + 1}", '', ''))
                    walk(item, depth + 2)
                if len(shown) < len(inner) and len(shown) == _ITEMS:
                    rows.append((depth + 1, '', more.format(n=len(inner) - _ITEMS), '', ''))
            except Exception:               # one value that makes no sense
                rows.append((depth, f"({tag >> 16:04X},{tag & 0xFFFF:04X})", '?', '', '?'))
    if getattr(ds, 'file_meta', None) is not None:
        walk(ds.file_meta, 0)
    walk(ds, 0)
    return rows


class _TagModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._head, self._all, self._words, self.rows = [''] * 4, [], [], []

    def name(self, head):
        self._head = head
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 3)

    def fill(self, rows=None, text=None):
        self.beginResetModel()
        self._all = self._all if rows is None else rows
        self._words = self._words if text is None else text.casefold().split()
        self.rows = [row for row in self._all if self._fits(row)] if self._words else self._all
        self.endResetModel()

    def _fits(self, row):
        text = ' '.join(row[1:]).casefold()
        bare = row[1].strip('()').replace(',', '').casefold()       # "00100010", "0010 0010" also find it
        return all(word in text or word in bare for word in self._words)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self._head[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        depth, *cells = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return '    ' * depth + cells[index.column()] if index.column() == 0 or (
                index.column() == 1 and not cells[0]) else cells[index.column()]
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 3:
            return cells[3] or None
        return None

    def line(self, n):
        return '\t'.join(self.rows[n][1:])


class TagWindow(QDialog):
    """Stays beside the images and says what the header of the one in the active panel does."""

    def __init__(self, tr, win):
        super().__init__(win)
        self._tr, self._win, self._shown = tr, win, None
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.which = QLabel()
        self.model = _TagModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 6)
        for column, letters in enumerate((18, 29, 5)):
            self.table.setColumnWidth(column, self.fontMetrics().averageCharWidth() * letters)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setHighlightSections(False)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        top.addWidget(self.which)
        box = QVBoxLayout(self)
        box.addLayout(top)
        box.addWidget(self.table, 1)
        box.addWidget(self.hint)
        self.retranslate()
        self.search.textChanged.connect(lambda text: self.model.fill(text=text))
        copy = QShortcut(QKeySequence(QKeySequence.StandardKey.Copy), self.table)
        copy.setContext(Qt.ShortcutContext.WidgetShortcut)
        copy.activated.connect(self.copy)
        # The panel, the tab, the layout and the image can all change: look what there is now.
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.follow)

    def retranslate(self):
        self.setWindowTitle(self._tr('tags_title'))
        self.search.setPlaceholderText(self._tr('tags_search'))
        self.model.name(self._tr('tags_head').split('|'))
        self.hint.setText(self._tr('tags_hint'))
        self._shown = None              # (what it says instead of tags is in a language too)

    def stand_aside(self, grid):
        """Where it appears the first time: at the right edge of the images, below the tabs."""
        room = self._win.screen().availableGeometry()
        corner = grid.mapToGlobal(QPoint(grid.width(), 0))
        height = min(760, room.height() * 3 // 4, max(320, room.bottom() + 1 - corner.y() - 48))
        size = QSize(min(900, room.width() * 9 // 20), height).expandedTo(self.minimumSizeHint())
        self.resize(size)
        self.move(max(room.left(), min(corner.x(), room.right() + 1) - size.width() - 16),       # (its frame)
                  max(room.top(), min(corner.y(), room.bottom() + 1 - size.height() - 48)))

    def showEvent(self, event):
        super().showEvent(event)
        self._shown = None
        self.follow()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        self.model.fill([])             # (it would keep what a closed tab had open)
        super().hideEvent(event)

    def follow(self):
        grid = self._win.viewer_grid
        p = None if self._win.shows_library() else grid.active_panel
        image = p.series[p.idx] if p is not None and p.series else None
        file = (str(image[0]), id(getattr(image[1], 'ds', image[1])), grid.hiding) if image is not None else ()
        if p is not None and p.player.on and self._shown is not None and self._shown[0] == file:
            return                      # the next frame of the same clip: when it stops
        now = file, image is not None and image_key(image)
        if now == self._shown:
            return
        self._shown = now
        if image is None or grid.hiding:
            self.which.setText(self._tr('tags_hidden') if image is not None else '')
            self.model.fill([])
            return
        at, total = p._virtual_idx_total()
        self.which.setText(f"Img {at + 1} / {total}")
        place = self.table.verticalScrollBar().value()
        self.model.fill(tag_rows(image[1], self._tr('tags_more')))
        self.table.verticalScrollBar().setValue(place)

    def copy(self):
        self.follow()                   # (another image may have come since: then nothing is chosen)
        chosen = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        if chosen:
            QApplication.clipboard().setText('\n'.join(map(self.model.line, chosen)))
