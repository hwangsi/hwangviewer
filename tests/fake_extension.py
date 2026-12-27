"""What a module that adds to the viewer looks like (hv_extend), for test_extend:
a box on one image that can be moved with the mouse, a panel, two buttons, an entry
for studies and a step of an export."""

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPen
from PyQt6.QtWidgets import QLabel

from hv_dicom import image_key

COLOUR = QColor(255, 0, 255)


class Box:
    """A layer.  box: [row, column, height, width]"""

    def __init__(self, image, box, told):
        self.key, self.box, self.told = image_key(image), box, told
        self._from = None

    def _here(self, view):
        return image_key(view.image) == self.key

    def paint(self, view, painter):
        if self._here(view):
            (x, y), (x2, y2) = view.to_screen(*self.box[:2]), view.to_screen(
                self.box[0] + self.box[2], self.box[1] + self.box[3])
            painter.fillRect(QRectF(x, y, x2 - x, y2 - y), COLOUR)
            painter.setPen(QPen(Qt.GlobalColor.white, 9))       # not to be left to the next one

    def press(self, view, pos):
        at = view.to_image(pos.x(), pos.y())
        if not self._here(view) or at is None or not (
                0 <= at[0] - self.box[0] <= self.box[2] and 0 <= at[1] - self.box[1] <= self.box[3]):
            return False
        self._from = at, list(self.box)
        self.told.append('press')
        return True

    def move(self, view, pos):
        (row, column), box = self._from
        at = view.to_image(pos.x(), pos.y())
        if at is not None:
            self.box = [box[0] + at[0] - row, box[1] + at[1] - column, *box[2:]]
            view.update()

    def release(self, view, pos):
        self._from = None
        self.told.append('release')

    def cancel(self, view):
        self.box = self._from[1]
        self._from = None
        self.told.append('cancel')


class Added:
    """What it has registered, and what it was told."""

    def __init__(self, host):
        self.host, self.told, self.mouse, self.exported = host, [], [], []
        host.title = 'Fake'
        self.button = host.add_action('Fake run', lambda on: self.told.append(('run', on)), 'F9')
        self.switch = host.add_action('Fake on', lambda on: self.told.append(('on', on)),
                                      checkable=True, always=True)
        self.dock = host.add_dock('Fake panel', QLabel('nothing here'))
        self.layer = None
        self.study_action = host.add_study_action(
            'Fake studies', lambda uids, root: self.told.append(('studies', uids, root and root['name'])),
            lambda root: root is None or root['kind'] == 'folder')
        self.step = host.add_export_step('Fake step', self.export)
        for event in ('opened', 'closed', 'shown', 'marks', 'language', 'leaving'):
            host.on(event, lambda *args, event=event: self.told.append((event, *args)))
        host.set_note('FOR TESTS')

    def box(self, image, box):
        self.layer = Box(image, box, self.mouse)
        self.host.add_layer(self.layer)

    def export(self, kind, folder, plans, is_cancelled):
        self.exported.append((kind, folder, [p['study_uid'] for p in plans], is_cancelled()))


added = None


def attach(host):
    global added
    added = Added(host)
