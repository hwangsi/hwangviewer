"""The help window: what the viewer and the library can do, and the keys for it.

Two pages, one for each.  The window opens at the one that belongs to the page on the
screen, and follows it while it is open (DicomViewer._help_page).

Every text is a tuple in the order of LANGS, so that all languages of a line are
together and none is forgotten; what is the same in all of them is a plain string.
{lib_…} is the text of a button or menu of the library, by its key in STRINGS: the
help then names it as the screen does.  A menu of the main window is in English in
every language.  A key that works, or a name on the screen, that changes: look here.
"""

import html
import string

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QLabel, QTabWidget, QTextBrowser, QVBoxLayout

LANGS = ('ko', 'en', 'es', 'ja', 'zh')

_WORDS = {
    'left':    ("왼쪽 드래그", "Left-drag", "Arrastrar izq.", "左ドラッグ", "左键拖动"),
    'right':   ("오른쪽 드래그", "Right-drag", "Arrastrar der.", "右ドラッグ", "右键拖动"),
    'middle':  ("가운데 드래그", "Middle-drag", "Arrastrar central", "中ドラッグ", "中键拖动"),
    'wheel':   ("휠", "Wheel", "Rueda", "ホイール", "滚轮"),
    'click':   ("클릭", "Click", "Clic", "クリック", "单击"),
    'double':  ("더블클릭", "Double-click", "Doble clic", "ダブルクリック", "双击"),
    'context': ("우클릭", "Right-click", "Clic derecho", "右クリック", "右键单击"),
    'drop':    ("끌어다 놓기", "Drag and drop", "Arrastrar y soltar", "ドラッグ＆ドロップ", "拖放"),
}

TITLE = ("도움말", "Help", "Ayuda", "ヘルプ", "帮助")
TIP = ("도움말 (F1)", "Help (F1)", "Ayuda (F1)", "ヘルプ (F1)", "帮助 (F1)")
PAGES = {
    'viewer':  ("🖼 뷰어", "🖼 Viewer", "🖼 Visor", "🖼 ビューア", "🖼 查看器"),
    'library': ("📚 라이브러리", "📚 Library", "📚 Biblioteca", "📚 ライブラリ", "📚 资料库"),
}

# page -> columns -> (title, [(key, what it does), ...]); no key: a remark across both
_VIEWER = (
    (
        (("📂 열기와 탭", "📂 Opening and tabs", "📂 Abrir y pestañas", "📂 開く・タブ", "📂 打开与标签页"), [
            ("Ctrl+O / Ctrl+Shift+O", (
                "파일 / 폴더 열기", "Open a file / a folder", "Abrir archivo / carpeta",
                "ファイル / フォルダを開く", "打开文件 / 文件夹")),
            ("{drop}", (
                "파일이나 폴더를 창에 놓아 열기. 폴더 여러 개는 탭 하나씩",
                "Files or a folder on the window. Several folders open in a tab each",
                "Archivos o una carpeta en la ventana. Varias carpetas: una pestaña cada una",
                "ファイルやフォルダをウィンドウへ。複数のフォルダは 1 つずつタブで開く",
                "把文件或文件夹拖到窗口。多个文件夹各开一个标签页")),
            ("W", (
                "라이브러리 ↔ 뷰어", "Library ↔ viewer", "Biblioteca ↔ visor", "ライブラリ ↔ ビューア",
                "资料库 ↔ 查看器")),
            ("Ctrl+Tab / Ctrl+Shift+Tab", (
                "다음 / 이전 탭", "Next / previous tab", "Pestaña siguiente / anterior", "次 / 前のタブ",
                "下一个 / 上一个标签页")),
            ("Ctrl+W", (
                "이 탭 닫기 (탭을 가운데 클릭해도 됨)", "Close this tab (or middle-click the tab)",
                "Cerrar esta pestaña (o clic central en ella)", "このタブを閉じる (タブの中クリックでも可)",
                "关闭此标签页（也可中键单击标签）")),
            ("C", (
                "닫기 선택: 다시 C나 Enter = 이 환자만, A = 모든 환자, Esc = 취소",
                "Close…: C again or Enter = this patient only, A = all patients, Esc = cancel",
                "Cerrar…: C otra vez o Intro = solo este paciente, A = todos, Esc = cancelar",
                "閉じる対象を選択: もう一度 C か Enter = この患者だけ、A = すべての患者、Esc = キャンセル",
                "选择关闭范围：再按 C 或 Enter = 仅此患者，A = 所有患者，Esc = 取消")),
            ("Ctrl+Q", ("종료", "Quit", "Salir", "終了", "退出")),
        ]),
        (("🖱 넘기기, 확대, 밝기", "🖱 Scrolling, zoom, brightness", "🖱 Desplazar, zoom, brillo",
          "🖱 送り・拡大・明るさ", "🖱 翻页、缩放、亮度"), [
            ("{wheel}, ↑ ↓ ← →, {left} ↕", (
                "슬라이스 넘기기", "Scroll through the slices", "Recorrer los cortes", "スライスを送る", "翻动层面")),
            ("PgUp / PgDn", (
                "이전 / 다음 영상 (클립은 통째로 하나)", "Previous / next image (a clip counts as one)",
                "Imagen anterior / siguiente (un clip cuenta como una)", "前 / 次の画像 (クリップは 1 枚と数える)",
                "上一幅 / 下一幅图像（片段算作一幅）")),
            ("Ctrl+{wheel}, {middle} ↕", ("확대 / 축소", "Zoom", "Zoom", "拡大 / 縮小", "放大 / 缩小")),
            ("{right}", (
                "↕ WL (밝기), ↔ WW (대비)", "↕ WL (brightness), ↔ WW (contrast)", "↕ WL (brillo), ↔ WW (contraste)",
                "↕ WL (明るさ)、↔ WW (コントラスト)", "↕ WL（亮度），↔ WW（对比度）")),
            ("1 … 7", (
                "CT의 W/L 프리셋: 복부, 폐, 뼈, 종격동, 간, 뇌, 혈관", "W/L presets for CT: abdomen, lung, bone, mediastinum, liver, brain, angio",
                "W/L para TC: abdomen, pulmón, hueso, mediastino, hígado, cerebro, angio",
                "CT の W/L プリセット: 腹部、肺、骨、縦隔、肝、脳、血管", "CT 的 W/L 预设：腹部、肺、骨、纵隔、肝、脑、血管")),
            ("Ctrl+L", (
                "W/L을 숫자로 넣기. 파일에 적힌 W/L은 툴바의 ◐ W/L에서 고르기",
                "W/L as numbers. Those that the file suggests are under ◐ W/L on the toolbar",
                "W/L con números. Los que propone el archivo están en ◐ W/L de la barra",
                "W/L を数値で入力。ファイルに書かれた W/L はツールバーの ◐ W/L から", "以数值输入 W/L。文件自带的 W/L 在工具栏的 ◐ W/L 中选择")),
            ("P", (
                "이동 모드 켜고 끄기. 켠 동안 {left}는 영상 옮기기",
                "Panning on / off. While on, {left} moves the image",
                "Desplazamiento sí / no. Activado, {left} mueve la imagen",
                "移動モードのオン / オフ。オンの間は{left}で画像を動かす", "平移模式开 / 关。开启时{left}移动图像")),
            ("R", (
                "활성 패널의 W/L과 반전 되돌리기 (확대와 위치는 그대로)",
                "Reset W/L and inversion of the active panel (zoom and position stay)",
                "Restablecer W/L e inversión del panel activo (conserva zoom y posición)",
                "アクティブパネルの W/L と反転を戻す (拡大と位置はそのまま)", "重置活动面板的 W/L 和反色（保留缩放和位置）")),
            ("Ctrl+G", (
                "모든 패널의 W/L, 확대, 방향, 반전, 위치, 간격 되돌리기",
                "Reset W/L, zoom, orientation, inversion, position and gaps of all panels",
                "Restablecer W/L, zoom, orientación, inversión, posición y espacios de todos los paneles",
                "全パネルの W/L・拡大・向き・反転・位置・間隔を戻す", "重置所有面板的 W/L、缩放、方向、反色、位置和间距")),
            ("S", (
                "클립 재생 / 정지 (영상 아래 막대의 ▶도 같음)", "Play / stop a clip (also ▶ on the bar below the image)",
                "Reproducir / detener un clip (también ▶ en la barra bajo la imagen)",
                "クリップの再生 / 停止 (画像下のバーの ▶ も同じ)", "播放 / 停止片段（图像下方的 ▶ 也可以）")),
        ]),
        (("🔄 방향과 반전", "🔄 Orientation and inversion", "🔄 Orientación e inversión", "🔄 向きと反転", "🔄 方向与反色"), [
            (". / ,", ("오른쪽 / 왼쪽으로 90° 회전", "Turn right / left by 90°", "Girar 90° a la derecha / izquierda",
                       "右 / 左に 90° 回転", "向右 / 向左旋转 90°")),
            ("H / V", ("좌우 / 상하 뒤집기", "Flip left-right / top-bottom", "Voltear izquierda-derecha / arriba-abajo",
                       "左右 / 上下反転", "左右 / 上下翻转")),
            ("I", ("흑백 반전", "Invert black and white", "Invertir blanco y negro", "白黒反転", "黑白反色")),
            ("", (
                "영상 가장자리의 글자가 환자의 방향입니다 (R·L 오른쪽·왼쪽, A·P 앞·뒤, H·F 머리·발). 돌리면 글자도 따라 돕니다. "
                "파일에 방향이 없으면 나오지 않습니다.",
                "The letters at the edges are the sides of the patient (R/L, A anterior, P posterior, H head, F feet) and go along "
                "when you turn the image. There are none if the file does not say.",
                "Las letras de los bordes son los lados del paciente (R derecha, L izquierda, A anterior, P posterior, H cabeza, "
                "F pies) y giran con la imagen. No aparecen si el archivo no lo indica.",
                "端の文字は患者の向き (R 右、L 左、A 前、P 後、H 頭、F 足) で、画像を回すと一緒に動きます。ファイルに向きがなければ表示されません。",
                "边缘的字母表示患者方位（R 右、L 左、A 前、P 后、H 头、F 足），随图像一起旋转。文件中没有方位信息时不显示。")),
        ]),
        (("⊞ 배치와 시리즈", "⊞ Layout and series", "⊞ Disposición y series", "⊞ レイアウトとシリーズ",
          "⊞ 布局与序列"), [
            ("Ctrl+1 / 2 / 3", (
                "1×1 / 2×2 / 3×3. 1×2, 2×3 등은 툴바의 Layout", "1×1 / 2×2 / 3×3. Others, such as 1×2 or 2×3: Layout on the toolbar",
                "1×1 / 2×2 / 3×3. Otras, como 1×2 o 2×3: Layout en la barra",
                "1×1 / 2×2 / 3×3。1×2 や 2×3 などはツールバーの Layout", "1×1 / 2×2 / 3×3。1×2、2×3 等见工具栏的 Layout")),
            ("{double}, Space", (
                "그 패널만 크게 ↔ 여러 패널", "This panel alone ↔ all panels", "Solo este panel ↔ varios paneles",
                "そのパネルだけ ↔ 複数パネル", "仅此面板 ↔ 多面板")),
            (("왼쪽 목록에서 {drop}", "{drop} from the list on the left", "{drop} desde la lista de la izquierda",
              "左の一覧から{drop}", "从左侧列表{drop}"), (
                "그 시리즈를 원하는 패널에. 놓을 패널에 초록 테두리가 보임",
                "Shows the series in the panel where you let go; it gets a green frame first",
                "Muestra la serie en el panel donde la suelte; antes aparece un marco verde",
                "放したパネルにそのシリーズを表示。対象のパネルは緑の枠で示される",
                "在松开处的面板中显示该序列；目标面板会先显示绿色边框")),
            (("왼쪽 목록 {double}", "{double} in the list on the left", "{double} en la lista de la izquierda",
              "左の一覧を{double}", "在左侧列表中{double}"), (
                "그 시리즈를 활성 패널에", "Shows the series in the active panel", "Muestra la serie en el panel activo",
                "そのシリーズをアクティブパネルに表示", "在活动面板中显示该序列")),
            ("◀ ▶, Fill", (
                "다음 시리즈들 보기, 빈 패널 채우기", "Go through the series, fill the empty panels",
                "Pasar las series, llenar los paneles vacíos", "次のシリーズへ、空のパネルを埋める", "翻看其他序列，填满空面板")),
            ("Shift+{left}", (
                "패널 사이 간격 좁히기와 겹치기 (PPT용). 숫자로 넣기: View → {menu_img_offset}",
                "Move the panels closer, also over each other (for slides). As numbers: View → {menu_img_offset}",
                "Acercar los paneles, incluso superponerlos (para diapositivas). Con números: View → {menu_img_offset}",
                "パネルの間隔を詰める・重ねる (PPT 用)。数値で入力: View → {menu_img_offset}",
                "缩小面板间距或重叠（用于 PPT）。输入数值：View → {menu_img_offset}")),
        ]),
        (("🔗 여러 패널 함께", "🔗 Panels together", "🔗 Paneles juntos", "🔗 パネルの連動", "🔗 面板联动"), [
            ("∞, Ctrl+{click}", (
                "패널을 묶기 / 풀기. 묶인 패널은 넘기기, W/L, 확대, 이동을 함께 함",
                "Link a panel / let it go. Linked panels scroll, zoom, move and change W/L together",
                "Vincular / soltar un panel. Los vinculados se desplazan, amplían, mueven y cambian W/L juntos",
                "パネルを連動 / 解除。連動したパネルは送り・W/L・拡大・移動が一緒に動く",
                "联动 / 解除面板。联动的面板一起翻页、调 W/L、缩放和移动")),
            ("X", (
                "Cross-reference 켜고 끄기. 켠 동안 클릭한 곳이 다른 패널에도 표시됨",
                "Cross-reference on / off. While on, the place you click is shown in the other panels",
                "Cross-reference sí / no. Activado, el punto en que hace clic se muestra en los demás paneles",
                "Cross-reference のオン / オフ。オンの間はクリックした位置が他のパネルにも表示される",
                "Cross-reference 开 / 关。开启时，单击的位置会显示在其他面板中")),
            ("Shift+{wheel}", (
                "묶인 패널 가운데 이것만 넘기기. 그 뒤로는 맞춘 높이대로 함께 움직임 (추적 검사의 높이 맞추기)",
                "Scrolls only this one of the linked panels; from then on they go together as you have matched them",
                "Desplaza solo este de los paneles vinculados; después avanzan juntos tal como los haya igualado",
                "連動中のこのパネルだけを送る。以後は合わせた高さのまま一緒に動く (経過比較の高さ合わせ)",
                "仅翻动联动面板中的这一个；之后按对齐后的层面一起移动（用于随访对比）")),
            ("L", (
                "기준선 켜고 끄기. 활성 패널의 단면이 다른 방향의 패널에 주황색 선으로 보임",
                "Reference lines on / off: where the slice of the active panel crosses the other panels, in orange",
                "Líneas de referencia sí / no: dónde corta el plano del panel activo a los demás, en naranja",
                "基準線のオン / オフ。アクティブパネルの断面が他の向きのパネルにオレンジの線で表示される",
                "参考线开 / 关：活动面板的层面在其他方向的面板中以橙色线显示")),
            (("b0, b1000 … 단추", "Buttons b0, b1000 …", "Botones b0, b1000 …", "b0, b1000 … ボタン", "b0、b1000 … 按钮"), (
                "DWI에서 그 b-value만 보기", "Only this b-value of a DWI series", "Solo ese valor b de una serie DWI",
                "DWI でその b 値だけを表示", "仅显示 DWI 的该 b 值")),
        ]),
    ),
    (
        (("🏷 화면의 글자", "🏷 Text on the image", "🏷 Texto sobre la imagen", "🏷 画像上の文字", "🏷 图像上的文字"), [
            ("T", (
                "태그와 주석 → 주석만 → 모두 숨김", "Tags and annotations → annotations only → neither",
                "Etiquetas y anotaciones → solo anotaciones → nada", "タグと注釈 → 注釈のみ → すべて非表示",
                "标签和标注 → 仅标注 → 全部隐藏")),
            ("Ctrl+D", (
                "영상의 DICOM 태그를 모두 보는 창. 검색할 수 있고, 영상을 넘기면 따라감",
                "All DICOM tags of the image in a window of their own; you can search, and it follows the image",
                "Todas las etiquetas DICOM de la imagen en otra ventana; permite buscar y sigue a la imagen",
                "画像の DICOM タグをすべて表示するウィンドウ。検索でき、画像を送ると追従する",
                "在单独窗口中显示图像的全部 DICOM 标签；可搜索，并随图像更新")),
            ("", (
                "마우스가 가리키는 화소의 값(CT는 HU)은 상태 표시줄 오른쪽에 나옵니다.",
                "The value of the pixel under the mouse (HU in CT) is at the right end of the status bar.",
                "El valor del píxel bajo el ratón (UH en TC) aparece a la derecha de la barra de estado.",
                "マウスの下の画素の値 (CT は HU) はステータスバーの右端に出ます。", "鼠标所指像素的值（CT 为 HU）显示在状态栏右端。")),
        ]),
        (("✏️ 주석과 측정", "✏️ Annotations and measurements", "✏️ Anotaciones y medidas", "✏️ 注釈と計測",
          "✏️ 标注与测量"), [
            ("Measure, Angle, Arrow, Text, ROI, Polygon", (
                "툴바나 Annotation 메뉴에서 고르고 영상 위에 그리기. 저장되어 다음에 열 때도 나옴",
                "Choose one on the toolbar or in the Annotation menu and draw on the image. Kept, and there again next time",
                "Elegir en la barra o en el menú Annotation y dibujar sobre la imagen. Se guardan para la próxima vez",
                "ツールバーか Annotation メニューで選び、画像の上に描く。保存され、次に開いたときも表示される",
                "在工具栏或 Annotation 菜单中选择后在图像上绘制。会保存，下次打开时仍然显示")),
            ("Angle", (
                "두 선을 차례로 끌거나 세 점을 클릭. 둘째 점이 꼭짓점", "Drag the two lines one after the other, or click three points; the second is the vertex",
                "Arrastrar las dos líneas una tras otra, o hacer clic en tres puntos; el segundo es el vértice",
                "2 本の線を順にドラッグするか 3 点をクリック。2 番目の点が頂点", "依次拖出两条线，或单击三点；第二点为顶点")),
            ("Polygon", (
                "윤곽을 끌어서 따라 그리거나 한 점씩 클릭. 닫기: 더블클릭, 첫 점, 우클릭, Enter. 한 점 취소: Backspace",
                "Drag along the outline, or click point by point. Close it: double-click, the first point, right-click, "
                "Enter. One point back: Backspace",
                "Arrastrar por el contorno o hacer clic punto por punto. Cerrar: doble clic, el primer punto, clic derecho, "
                "Intro. Un punto atrás: Retroceso",
                "輪郭をドラッグしてなぞるか、1 点ずつクリック。閉じる: ダブルクリック、最初の点、右クリック、Enter。1 点戻す: Backspace",
                "沿轮廓拖动描绘，或逐点单击。闭合：双击、第一个点、右键、Enter。退回一点：Backspace")),
            ("Pointer, Esc", (
                "보통 화살표로 돌아가기. 고른 도구와 Pan이 꺼지고, 그리던 것은 버림",
                "Back to the plain pointer: no tool, no Pan; what is half drawn is dropped",
                "Volver al puntero normal: sin herramienta ni Pan; lo dibujado a medias se descarta",
                "通常のポインターに戻る。選んだツールと Pan を終了し、描きかけは破棄",
                "回到普通指针：退出所选工具和 Pan，未画完的内容会丢弃")),
            ("{left}", (
                "주석을 잡아 옮기기 (값도 다시 계산). 값이 적힌 상자만 옮길 수도 있음",
                "Move an annotation by its line (its values are measured again), or only the box with the values",
                "Mover una anotación por su línea (se vuelve a medir), o solo el cuadro de valores",
                "注釈の線をつかんで移動 (値も再計算)。値の枠だけの移動も可", "抓住标注移动（重新计算数值），也可只移动数值框")),
            ("{context}", (
                "가리킨 주석 지우기", "Delete the annotation under the mouse", "Eliminar la anotación bajo el ratón",
                "指した注釈を削除", "删除所指的标注")),
            ("Delete / Ctrl+Z", (
                "이 영상의 마지막 주석 지우기 / 되돌리기", "Delete the last annotation of this image / undo",
                "Eliminar la última anotación de esta imagen / deshacer", "この画像の最後の注釈を削除 / 元に戻す",
                "删除此图像的最后一个标注 / 撤销")),
            ("CLR / CLR All", (
                "활성 패널의 시리즈 / 이 탭 전체의 주석 지우기", "Delete the annotations of the series in the active panel / of the whole tab",
                "Eliminar las anotaciones de la serie del panel activo / de toda la pestaña",
                "アクティブパネルのシリーズ / タブ全体の注釈を削除", "删除活动面板的序列 / 整个标签页的标注")),
            ("Annotation → Save Measurements...", (
                "이 탭의 거리, 각도, ROI 값을 Excel이나 CSV로 저장",
                "Save the distances, angles and ROI values of this tab for Excel or as CSV",
                "Guardar las distancias, los ángulos y los valores ROI de esta pestaña para Excel o como CSV",
                "このタブの距離・角度・ROI の値を Excel か CSV で保存", "将此标签页的距离、角度和 ROI 值保存为 Excel 或 CSV")),
            ("", (
                "거리가 mm가 아니라 px로 나오면 그 자리의 축척을 파일에서 확인할 수 없다는 뜻입니다.",
                "A distance in px instead of mm means that the file gives no reliable scale at that place.",
                "Una distancia en px en vez de mm significa que el archivo no da una escala fiable en ese punto.",
                "距離が mm でなく px で表示されるのは、その位置の縮尺をファイルから確認できないという意味です。",
                "距离以 px 而非 mm 显示，表示无法从文件中确认该处的比例。")),
        ]),
        (("★ 대표 영상", "★ Key images", "★ Imágenes clave", "★ 代表画像", "★ 关键图像"), [
            ("K", (
                "대표 영상으로 표시 / 해제", "Mark as a key image / unmark", "Marcar como imagen clave / desmarcar",
                "代表画像にする / 外す", "标记为关键图像 / 取消")),
            ("Shift+K", (
                "대표 영상만 보기 / 원래 시리즈로", "Key images only / back to the series", "Solo imágenes clave / volver a la serie",
                "代表画像だけを表示 / 元のシリーズへ", "仅看关键图像 / 返回原序列")),
        ]),
        (("⇆ 두 검사 비교", "⇆ Comparing two studies", "⇆ Comparar dos estudios", "⇆ 2 つの検査の比較", "⇆ 两次检查对比"), [
            (("탭 {context} → {compare_menu}", "{context} on a tab → {compare_menu}", "{context} en una pestaña → {compare_menu}",
              "タブを{context} → {compare_menu}", "标签页{context} → {compare_menu}"), (
                "두 검사를 한 탭에 나란히. 비슷한 시리즈끼리 짝이 되고 ◀ ▶로 다음 짝. View 메뉴에도 있음",
                "Both studies side by side in one tab. Series that are alike are paired; ◀ ▶ goes to the next pair. Also in the View menu",
                "Ambos estudios en paralelo en una pestaña. Las series parecidas se emparejan; ◀ ▶ pasa al par siguiente. También en View",
                "2 つの検査を 1 つのタブに並べる。似たシリーズが組になり、◀ ▶ で次の組へ。View メニューにもある",
                "在一个标签页中并排显示两次检查。相似的序列配成一对，◀ ▶ 切换到下一对。View 菜单中也有")),
            ("{lib_compare}", (
                "라이브러리에서 스터디 둘을 골라 {context}", "In the library: select two studies and {context}",
                "En la biblioteca: seleccione dos estudios y {context}", "ライブラリで検査を 2 つ選んで{context}",
                "在资料库中选择两个检查后{context}")),
        ]),
        (("📋 복사와 저장", "📋 Copying and saving", "📋 Copiar y guardar", "📋 コピーと保存", "📋 复制与保存"), [
            ("Ctrl+C / Ctrl+S", (
                "활성 패널의 영상 복사 / 저장", "Copy / save the image of the active panel",
                "Copiar / guardar la imagen del panel activo", "アクティブパネルの画像をコピー / 保存",
                "复制 / 保存活动面板的图像")),
            ("Ctrl+Shift+C / Ctrl+Shift+S", (
                "모든 패널을 한 장으로 복사 / 저장 (테두리와 툴바는 빠짐)",
                "Copy / save all panels as one picture (without borders and toolbar)",
                "Copiar / guardar todos los paneles en una imagen (sin bordes ni barra)",
                "全パネルを 1 枚の画像としてコピー / 保存 (枠とツールバーは除く)",
                "将所有面板作为一张图片复制 / 保存（不含边框和工具栏）")),
            ("Ctrl+Alt+C / Ctrl+Alt+S", (
                "끌어서 고른 영역 복사 / 저장 (Esc = 취소)", "Copy / save an area that you drag open (Esc = cancel)",
                "Copiar / guardar el área que marque arrastrando (Esc = cancelar)",
                "ドラッグで選んだ領域をコピー / 保存 (Esc = キャンセル)", "复制 / 保存拖动选取的区域（Esc = 取消）")),
            ("Ctrl+M", (
                "넘기는 모습이나 클립을 동영상으로 저장. MP4(강의, 전송)나 GIF. 환자 정보는 고를 때만 들어감",
                "Saves the scrolling or a clip as a movie: MP4 or GIF. Patient details go in only if you choose so",
                "Guarda el recorrido o un clip como vídeo: MP4 o GIF. Los datos del paciente solo se incluyen si lo elige",
                "送る様子やクリップを動画で保存。MP4 か GIF。患者情報は選んだときだけ入る",
                "将翻页过程或片段保存为视频：MP4 或 GIF。仅在选择时才包含患者信息")),
            ("File → Save PowerPoint...", (
                "대표 영상이나 지금 화면을 슬라이드로 저장. 영상마다 따로 옮길 수 있음",
                "Saves the key images, or the panels as they are, as slides; each image can be moved by itself",
                "Guarda las imágenes clave, o los paneles como están, en diapositivas; cada imagen se puede mover por separado",
                "代表画像や今の画面をスライドとして保存。画像は 1 枚ずつ動かせる",
                "将关键图像或当前画面保存为幻灯片；每幅图像可单独移动")),
        ]),
    ),
)

_LIBRARY = (
    (
        (("📁 폴더 등록", "📁 Adding folders", "📁 Añadir carpetas", "📁 フォルダの登録", "📁 添加文件夹"), [
            ("{lib_add_folder}, {drop}", (
                "DICOM 폴더를 등록하면 스터디 목록이 됩니다. 파일은 제자리에 두고 읽기만 합니다",
                "Add a DICOM folder and its studies are listed. The files stay where they are and are only read",
                "Añada una carpeta DICOM y se listan sus estudios. Los archivos no se mueven: solo se leen",
                "DICOM フォルダを登録すると検査の一覧になる。ファイルは元の場所のまま、読むだけ",
                "添加 DICOM 文件夹后列出其中的检查。文件留在原处，只读取")),
            (("이름 앞의 화살표", "Arrow before a name", "Flecha ante un nombre", "名前の前の矢印", "名称前的箭头"), (
                "하위 폴더 펼치기. 고르면 그 안의 스터디만 나옴", "Shows the subfolders. Choose one to see only its studies",
                "Muestra las subcarpetas. Elija una para ver solo sus estudios",
                "サブフォルダを表示。選ぶとその中の検査だけになる", "展开子文件夹。选中后只显示其中的检查")),
            ("{context} → {lib_rescan}", (
                "바뀐 파일 다시 읽기 (프로그램을 켤 때는 저절로 함)", "Reads what has changed (done by itself at the start of the program)",
                "Lee lo que ha cambiado (al iniciar el programa se hace solo)",
                "変わったファイルを読み直す (起動時は自動)", "重新读取有变化的文件（启动程序时自动进行）")),
            ("{context} → {lib_dir_new}", (
                "그 폴더 안에 빈 폴더 만들기", "Makes an empty folder in that folder", "Crea una carpeta vacía dentro de esa",
                "そのフォルダの中に空のフォルダを作る", "在该文件夹中新建空文件夹")),
        ]),
        (("🔍 찾기", "🔍 Finding studies", "🔍 Buscar", "🔍 探す", "🔍 查找"), [
            (("글자 입력, Ctrl+F", "Just type, or Ctrl+F", "Escribir, o Ctrl+F", "文字を入力、Ctrl+F", "直接输入，或 Ctrl+F"), (
                "이름, ID, 검사명, 메모, 태그, 폴더 이름에서 검색. 여러 단어는 모두 든 것만",
                "Searches name, ID, description, memo, tags and folder names. Several words: only studies with all of them",
                "Busca en nombre, ID, descripción, notas, etiquetas y carpetas. Varias palabras: solo con todas ellas",
                "名前・ID・検査名・メモ・タグ・フォルダ名を検索。複数の語はすべてを含むものだけ",
                "搜索姓名、ID、检查名称、备注、标签和文件夹名。多个词须全部包含")),
            ("Backspace / Esc", (
                "검색어의 끝 글자 지우기 / 검색 지우기", "Delete the last letter / clear the search",
                "Borrar la última letra / borrar la búsqueda", "検索語の最後の文字を消す / 検索を消す",
                "删除最后一个字符 / 清除搜索")),
            (("위쪽 단추", "Buttons at the top", "Botones de arriba", "上のボタン", "上方按钮"), (
                "기간과 종류(CT, MR …)로 좁히기", "Narrow down by date and by modality (CT, MR …)",
                "Limitar por fecha y modalidad (CT, MR …)", "期間と種類 (CT, MR …) で絞り込む", "按日期和类型（CT、MR …）筛选")),
            ("{lib_sf_save}", (
                "지금 조건을 이름 붙여 왼쪽에 두기 (조건이 있을 때 검색란 끝에 나옴)",
                "Keeps the present search under a name on the left (at the end of the search box, when something is set)",
                "Guarda la búsqueda actual con un nombre a la izquierda (al final del cuadro de búsqueda)",
                "今の条件に名前を付けて左に残す (条件があるとき検索欄の端に表示)",
                "将当前条件命名后保存在左侧（设有条件时显示在搜索框末端）")),
            (("열 제목 {click}", "{click} on a column title", "{click} en el título de una columna", "列の見出しを{click}",
              "{click}列标题"), (
                "정렬. 상태순은 {context} → {lib_sort_status}", "Sorts. By status: {context} → {lib_sort_status}",
                "Ordena. Por estado: {context} → {lib_sort_status}", "並べ替え。状態順は{context} → {lib_sort_status}",
                "排序。按状态：{context} → {lib_sort_status}")),
            (("열 경계 끌기", "Drag the edge of a column", "Arrastrar el borde de una columna", "列の境界をドラッグ", "拖动列边界"), (
                "열의 폭 바꾸기. {lib_col_desc}보다 오른쪽 열은 왼쪽 경계를 끌면 그 열이 넓어짐",
                "Changes the width. Columns to the right of {lib_col_desc} get wider by their left edge",
                "Cambia el ancho. Las columnas a la derecha de {lib_col_desc} se ensanchan por su borde izquierdo",
                "列の幅を変える。{lib_col_desc}より右の列は左の境界を引くと広がる",
                "改变列宽。{lib_col_desc}右侧的列拖动其左边界来加宽")),
        ]),
        (("☑ 고르기와 열기", "☑ Selecting and opening", "☑ Seleccionar y abrir", "☑ 選ぶ・開く", "☑ 选择与打开"), [
            ("{double}, Enter", (
                "스터디 열기. 여러 개를 골랐으면 Enter로 탭 하나씩 (한 번에 6개까지)",
                "Opens the study. With several selected, Enter opens a tab for each (up to 6 at a time)",
                "Abre el estudio. Con varios seleccionados, Intro abre una pestaña para cada uno (hasta 6)",
                "検査を開く。複数選択時は Enter で 1 つずつタブに (一度に 6 件まで)",
                "打开检查。选中多个时按 Enter 各开一个标签页（一次最多 6 个）")),
            ("Ctrl+{click} / Shift+{click}", (
                "하나씩 더 고르기 / 여기까지 모두 고르기", "Select one more / everything up to here",
                "Añadir uno / todo hasta aquí", "1 件ずつ追加 / ここまでまとめて選択", "逐个添加 / 选择到此处")),
            ("◢, Ctrl+A", (
                "목록에 보이는 스터디 모두 고르기 (맨 왼쪽 위 칸)", "Selects all studies in the list (the corner at the upper left)",
                "Selecciona todos los estudios de la lista (la esquina superior izquierda)",
                "一覧の検査をすべて選択 (左上の角)", "选择列表中的所有检查（左上角）")),
            (("시리즈 그림 {double}", "{double} on a series picture", "{double} en la imagen de una serie",
              "シリーズの画像を{double}", "{double}序列缩略图"), (
                "그 시리즈를 활성 패널로 열기", "Opens the study with this series in the active panel",
                "Abre el estudio con esa serie en el panel activo", "そのシリーズをアクティブパネルで開く",
                "在活动面板中打开该序列")),
            ("W", ("뷰어로 돌아가기", "Back to the viewer", "Volver al visor", "ビューアに戻る", "返回查看器")),
        ]),
        (("📝 표시와 메모", "📝 Status and notes", "📝 Estado y notas", "📝 状態とメモ", "📝 状态与备注"), [
            ("{lib_status}, ★, {lib_tags}, {lib_memo}", (
                "오른쪽 아래에서 적으면 저절로 저장. 다시 스캔해도 남음", "At the lower right; saved by itself, and kept when a folder is scanned again",
                "Abajo a la derecha; se guardan solos y se conservan al volver a leer la carpeta",
                "右下で入力すると自動で保存。再スキャンしても残る", "在右下方填写，自动保存，重新扫描后仍保留")),
            (("⚠ 이름 앞", "⚠ before a name", "⚠ ante un nombre", "名前の前の ⚠", "姓名前的 ⚠"), (
                "여러 환자의 파일이 한 스터디로 묶인 자료. 측정에 쓰지 마세요",
                "Files of several patients are in one study. Do not use it for measurements",
                "Hay archivos de varios pacientes en un mismo estudio. No lo use para medir",
                "複数の患者のファイルが 1 つの検査に混ざっている。計測には使わないこと",
                "一个检查中混有多名患者的文件。请勿用于测量")),
            (("회색 줄", "Grey line", "Línea gris", "灰色の行", "灰色的行"), (
                "드라이브가 연결되어 있지 않음. 다시 연결하면 열림", "Its drive is not connected. Connect it to open the study",
                "Su unidad no está conectada. Conéctela para abrirlo", "ドライブが未接続。接続すれば開ける",
                "驱动器未连接。重新连接后即可打开")),
        ]),
    ),
    (
        (("🗂 컬렉션", "🗂 Collections", "🗂 Colecciones", "🗂 コレクション", "🗂 合集"), [
            ("", (
                "연구나 강의에 쓸 스터디를 모아 두는 곳입니다. 언제나 복사본이라 원본은 바뀌지 않습니다.",
                "Studies put together for a project or a lecture. They are always copies: the originals do not change.",
                "Estudios reunidos para un proyecto o una clase. Siempre son copias: los originales no cambian.",
                "研究や講義に使う検査をまとめる場所です。常にコピーなので、元のファイルは変わりません。",
                "用于汇集研究或教学所需的检查。始终是副本，原文件不会改变。")),
            ("{lib_cl_new}", (
                "이름, 저장 위치, 용도, 익명화 여부 정하기", "Its name, place, purpose, and whether its copies are de-identified",
                "Nombre, lugar, uso, y si las copias se anonimizan", "名前・保存先・用途・匿名化の有無を決める",
                "设定名称、位置、用途以及是否匿名化")),
            ("{drop}, {context} → {lib_cl_add_to}", (
                "고른 스터디를 컬렉션으로 복사. 다른 일을 하는 동안에도 계속되고, 중지했으면 다시 넣어 이어서 복사",
                "Copies the selected studies. It goes on while you do something else; if it was stopped, add them again and it "
                "carries on",
                "Copia los estudios seleccionados. Sigue mientras hace otra cosa; si se detuvo, añádalos otra vez y continúa",
                "選んだ検査をコピー。他の作業中も続き、中止した場合はもう一度入れると続きからコピー",
                "复制所选检查。进行其他操作时也会继续；若中途停止，再次添加即可接着复制")),
            ("{context} → {lib_sub_new}", (
                "컬렉션 안을 폴더처럼 나누기 (3단계까지)", "Divides a collection like folders (up to 3 levels)",
                "Divide una colección como carpetas (hasta 3 niveles)", "コレクションの中をフォルダのように分ける (3 階層まで)",
                "像文件夹一样划分合集（最多 3 级）")),
            (("하위 컬렉션에 {drop}", "{drop} on a sub-collection", "{drop} en una subcolección", "サブコレクションへ{drop}",
              "{drop}到子合集"), (
                "같은 컬렉션의 스터디는 복사하지 않고 그리로 옮김. {context} → {lib_sub_move}도 같음",
                "Studies of the same collection are moved there, not copied. Also {context} → {lib_sub_move}",
                "Los estudios de la misma colección se mueven allí, no se copian. También {context} → {lib_sub_move}",
                "同じコレクションの検査はコピーせずに移す。{context} → {lib_sub_move}も同じ",
                "同一合集的检查会移动到那里而不是复制。也可用{context} → {lib_sub_move}")),
            ("{lib_cl_take_out} / {lib_cl_delete}", (
                "복사본은 휴지통으로 감", "The copies go to the recycle bin", "Las copias van a la papelera", "コピーはごみ箱へ",
                "副本会移入回收站")),
        ]),
        (("🔒 익명화 사본", "🔒 De-identified copies", "🔒 Copias anonimizadas", "🔒 匿名化コピー", "🔒 匿名副本"), [
            ("{lib_an_from}", (
                "이름과 ID 대신 번호가 든 새 파일로 복사 (컬렉션 {context})", "New files with a number in place of name and ID ({context} on a collection)",
                "Archivos nuevos con un número en vez de nombre e ID ({context} en una colección)",
                "名前と ID の代わりに番号を入れた新しいファイル (コレクションを{context})",
                "用编号代替姓名和 ID 的新文件（{context}合集）")),
            ("{lib_an_table}", (
                "번호와 환자를 잇는 표. 이 PC의 라이브러리에만 있으니 따로 보관하세요",
                "Which number is which patient. Only the library on this PC knows: keep a copy",
                "Qué número es qué paciente. Solo lo sabe la biblioteca de este PC: guarde una copia",
                "番号と患者の対応表。この PC のライブラリにしかないので、別に保管すること",
                "编号与患者的对照表。只存在于本机的资料库中，请另行保存")),
            ("", (
                "보통 컬렉션에는 환자 이름이 그대로 있습니다. 남에게 줄 때는 익명화 사본을 쓰고, 건네기 전에 영상을 직접 확인하세요.",
                "An ordinary collection holds the names of the patients. Give away de-identified copies only, and look at the "
                "images yourself first.",
                "Una colección normal contiene los nombres de los pacientes. Entregue solo copias anonimizadas y mire antes las "
                "imágenes.",
                "通常のコレクションには患者名がそのまま入っています。渡すときは匿名化コピーを使い、事前に画像を自分で確認してください。",
                "普通合集包含患者姓名。对外提供时请使用匿名副本，并事先亲自查看图像。")),
        ]),
        (("🎓 연구와 교육", "🎓 Research and teaching", "🎓 Investigación y docencia", "🎓 研究と教育", "🎓 研究与教学"), [
            ("{context} → {lib_cl_purpose}", (
                "{lib_pp_research}, {lib_pp_teaching}으로 정하면 스터디마다 적는 칸이 오른쪽에 나옴",
                "As {lib_pp_research} or {lib_pp_teaching}, a form for each study appears on the right",
                "Con {lib_pp_research} o {lib_pp_teaching} aparece a la derecha un formulario por estudio",
                "{lib_pp_research}か{lib_pp_teaching}にすると、検査ごとの入力欄が右に出る",
                "设为{lib_pp_research}或{lib_pp_teaching}后，右侧会出现每个检查的填写栏")),
            ("{lib_q_hide}", (
                "교육 컬렉션에서 제목, 소견, 진단, 검사명, 태그, 메모를 가리기. 컬렉션과 시리즈의 이름은 그대로 보임. "
                "{lib_q_show}는 고른 증례만",
                "Hides title, findings, diagnoses, study description, tags and memo in a teaching collection. The names of "
                "collections and series stay visible. {lib_q_show}: for the selected case only",
                "Oculta título, hallazgos, diagnósticos, descripción, etiquetas y nota en una colección docente. Los nombres "
                "de las colecciones y series siguen visibles. {lib_q_show}: solo el caso elegido",
                "教育コレクションでタイトル、所見、診断、検査名、タグ、メモを隠す。コレクションとシリーズの名前は見えたまま。"
                "{lib_q_show}は選んだ症例だけ",
                "在教学合集中隐藏标题、所见、诊断、检查描述、标签和备注。合集和序列的名称仍然可见。{lib_q_show}仅针对所选病例")),
        ]),
        (("📤 내보내기 ({context})", "📤 Taking out ({context})", "📤 Exportar ({context})", "📤 書き出し ({context})",
          "📤 导出（{context}）"), [
            ("{lib_ex_menu}", (
                "CD나 PACS용 DICOM 폴더(DICOMDIR), 분석용 NIfTI", "A DICOM folder for CD or PACS (DICOMDIR), or NIfTI for analysis",
                "Carpeta DICOM para CD o PACS (DICOMDIR), o NIfTI para análisis",
                "CD・PACS 用の DICOM フォルダ (DICOMDIR)、解析用の NIfTI", "用于光盘或 PACS 的 DICOM 文件夹（DICOMDIR），或用于分析的 NIfTI")),
            ("{lib_ms_menu}", (
                "거리와 ROI 값을 표로", "The distances and ROI values as a table", "Las distancias y los valores ROI en una tabla",
                "距離と ROI の値を表に", "将距离和 ROI 值保存为表格")),
            ("{lib_cl_list}", (
                "컬렉션의 스터디와 적은 칸을 표로", "The studies of a collection, with what was entered, as a table",
                "Los estudios de una colección, con lo anotado, en una tabla", "コレクションの検査と入力内容を表に",
                "将合集的检查和填写内容保存为表格")),
        ]),
        (("⋯ 라이브러리 관리", "⋯ Managing the library", "⋯ Gestionar la biblioteca", "⋯ ライブラリの管理", "⋯ 管理资料库"), [
            ("{lib_export}", (
                "프로그램과 같은 폴더에 두면 USB로 옮겨 쓸 수 있음", "Next to the program, it can be used from a USB stick",
                "Junto al programa, se puede usar desde una memoria USB", "プログラムと同じフォルダに置けば USB で持ち運べる",
                "放在程序旁边即可通过 U 盘携带使用")),
            ("{lib_import}", (
                "다른 PC의 목록, 메모, 주석을 합치기", "Adds the lists, notes and annotations of another PC",
                "Añade las listas, notas y anotaciones de otro PC", "別の PC の一覧・メモ・注釈を取り込む",
                "合并其他电脑的列表、备注和标注")),
            ("{lib_wipe}", (
                "공용 PC를 떠날 때. 연결표도 사라지고 다시 만들 수 없음",
                "Before leaving a shared PC. The linking tables go too and cannot be made again",
                "Antes de dejar un PC compartido. También se borran las tablas de correspondencia, que no se pueden rehacer",
                "共用 PC を離れるとき。対応表も消え、作り直せない", "离开公用电脑时使用。对照表也会消失且无法重建")),
        ]),
    ),
)
_CONTENT = {'viewer': _VIEWER, 'library': _LIBRARY}

_ONE_COLUMN = 900           # narrower than this, the second column goes below the first


def page_html(page, lang, tr, columns=2):
    """One page of the help in one language.  tr(key) -> the text of a button."""
    at = LANGS.index(lang) if lang in LANGS else 0

    class Names(dict):
        def __missing__(self, key):
            return _WORDS[key][at] if key in _WORDS else tr(key).strip()
    names = Names()

    def say(text):
        text = text if isinstance(text, str) else text[at]
        return html.escape(string.Formatter().vformat(text, (), names), quote=False)

    def section(title, rows):
        lines = [f"<h3 style='color:#6cb6ff; margin-top:14px; margin-bottom:4px;'>{say(title)}</h3>",
                 "<table width='100%' cellpadding='4' cellspacing='0'>"]
        for key, text in rows:
            lines.append(
                f"<tr><td width='34%'><b>{say(key)}</b></td><td>{say(text)}</td></tr>" if key else
                f"<tr><td colspan='2' style='color:#a8a8a8;'>{say(text)}</td></tr>")
        return ''.join((*lines, "</table>"))
    parts = [''.join(section(*s) for s in column) for column in _CONTENT[page]]
    if columns == 1:
        return ''.join(parts)
    return ("<table width='100%' cellspacing='0' cellpadding='0'><tr>"
            f"<td width='50%' valign='top' style='padding-right:18px;'>{parts[0]}</td>"
            f"<td width='50%' valign='top' style='padding-left:18px;'>{parts[1]}</td></tr></table>")


class HelpWindow(QDialog):
    """Not modal: it can stay open next to what it explains."""

    def __init__(self, tr, lang, parent=None):
        """tr(key), lang() -> the present language"""
        super().__init__(parent)
        self._tr, self._lang = tr, lang
        self._columns = 0
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setStyleSheet("HelpWindow { background:#161616; }")
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self._pages = {}
        for page in PAGES:
            browser = self._pages[page] = QTextBrowser()
            browser.setOpenExternalLinks(False)
            browser.setStyleSheet("QTextBrowser { background:#1e1e1e; color:#ddd; font-size:14px; border:none; "
                                  "padding:4px 10px; }")
            self.tabs.addTab(browser, '')
        box = QVBoxLayout(self)
        box.setContentsMargins(8, 8, 8, 8)
        box.addWidget(self.tabs)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color:#e0a040; padding:4px 10px;")
        box.addWidget(self.notice)
        room = (parent.screen() if parent is not None else self.screen()).availableGeometry()
        self.resize(min(int(room.width() * 0.8), 1240), min(int(room.height() * 0.85), 940))

    def open_at(self, page):
        self.turn_to(page)
        self.show()
        self.raise_()
        self.activateWindow()

    def turn_to(self, page):
        self.tabs.setCurrentWidget(self._pages[page])

    def page(self):
        return next(p for p, browser in self._pages.items() if browser is self.tabs.currentWidget())

    def retranslate(self):
        lang = self._lang()
        at = LANGS.index(lang) if lang in LANGS else 0
        self.setWindowTitle(TITLE[at])
        self.notice.setText("⚠ " + self._tr('not_for_diagnosis'))
        for i, (page, browser) in enumerate(self._pages.items()):
            self.tabs.setTabText(i, PAGES[page][at])
            bar = browser.verticalScrollBar()
            was = bar.value() / max(1, bar.maximum())
            browser.setHtml(page_html(page, lang, self._tr, self._columns))
            bar.setValue(round(was * bar.maximum()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        columns = 1 if self.width() < _ONE_COLUMN else 2
        if columns != self._columns:
            self._columns = columns
            self.retranslate()
