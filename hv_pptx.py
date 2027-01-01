"""A PowerPoint file (.pptx) with pictures, by the standard library alone.

    write(path, [[Picture(png, x, y, w, h), ...], ...])         # a list for each slide

The slides are 16:9 on black.  Each has the place for a title, which is not seen in a
show until something is written in it.  No text is put in: whose the images are is not
for a lecture.  No Qt here.
"""

import os
import uuid
import zipfile
from collections import namedtuple

from hv_collection import give_name, take_away, there_now

WIDTH, HEIGHT = 1280, 720           # of a slide, in the units that the pictures are placed in
ROOM = 40, 84, 1200, 612            # x, y, width, height of what is below the title
Picture = namedtuple('Picture', 'png x y w h')

_EMU = 9525                         # of the file format, for each of these units
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_OFFICE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_SPACES = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
           f'xmlns:r="{_OFFICE}" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
_TYPE = 'application/vnd.openxmlformats-officedocument.presentationml.'
_GROUP = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>'
          '<a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>')
_COLOURS = {'dk1': '000000', 'lt1': 'FFFFFF', 'dk2': '1F2937', 'lt2': 'E5E7EB', 'accent1': '3B82F6',
            'accent2': 'EF4444', 'accent3': '22C55E', 'accent4': 'EAB308', 'accent5': 'A855F7', 'accent6': '06B6D4',
            'hlink': '60A5FA', 'folHlink': 'C084FC'}


def fit(size, room):
    """Where a picture of this size goes in the middle of a place (x, y, w, h) -> the same four."""
    x, y, w, h = room
    k = min(w / size[0], h / size[1])
    width, height = size[0] * k, size[1] * k
    return x + (w - width) / 2, y + (h - height) / 2, width, height


def places(n, room=ROOM, gap=8):
    """n places of one size beside and below each other, as large as they can be for square pictures."""
    x, y, w, h = room
    rows = min(range(1, n + 1), key=lambda r: -min(w / -(-n // r), h / r))
    columns = -(-n // rows)
    width, height = (w - gap * (columns - 1)) / columns, (h - gap * (rows - 1)) / rows
    return [(x + (i % columns) * (width + gap), y + (i // columns) * (height + gap), width, height) for i in range(n)]


def _box(x, y, w, h):
    return ('<a:xfrm><a:off x="{}" y="{}"/><a:ext cx="{}" cy="{}"/></a:xfrm>'
            .format(*(max(0, round(v * _EMU)) for v in (x, y, w, h))))


def _relations(items):
    return (_HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + ''.join(f'<Relationship Id="{i}" Type="{_OFFICE}/{kind}" Target="{to}"/>' for i, kind, to in items)
            + '</Relationships>')


def _title(placed):
    return ('<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            f'<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr>{placed}</p:spPr><p:txBody>'
            + ('<a:bodyPr anchor="ctr"><a:normAutofit/></a:bodyPr>' if placed else '<a:bodyPr/>')
            + '<a:lstStyle/><a:p><a:endParaRPr lang="ko-KR"/></a:p></p:txBody></p:sp>')


def _slide(pictures):
    out = [_HEAD, f'<p:sld {_SPACES}><p:cSld><p:spTree>{_GROUP}', _title('')]
    for i, pic in enumerate(pictures):
        out.append(
            f'<p:pic><p:nvPicPr><p:cNvPr id="{i + 3}" name="Image {i + 1}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/>'
            f'</p:cNvPicPr><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rId{i + 2}"/><a:stretch><a:fillRect/>'
            f'</a:stretch></p:blipFill><p:spPr>{_box(*pic[1:])}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            '</p:spPr></p:pic>')
    out.append('</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')
    return ''.join(out)


def _theme():
    font = '<a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    return (
        _HEAD + '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Images on black">'
        '<a:themeElements><a:clrScheme name="Images on black">'
        + ''.join(f'<a:{k}><a:srgbClr val="{v}"/></a:{k}>' for k, v in _COLOURS.items())
        + f'</a:clrScheme><a:fontScheme name="Images on black"><a:majorFont>{font}</a:majorFont>'
        f'<a:minorFont>{font}</a:minorFont></a:fontScheme><a:fmtScheme name="Images on black">'
        f'<a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>' + f'<a:ln w="6350">{fill}</a:ln>' * 3
        + '</a:lnStyleLst><a:effectStyleLst>' + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3
        + f'</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')


def _master():
    colours = ('<p:clrMap bg1="dk1" tx1="lt1" bg2="dk2" tx2="lt2" '
               + ' '.join(f'{k}="{k}"' for k in _COLOURS if k[:2] not in ('dk', 'lt')) + '/>')
    level = ('<a:lvl1pPr marL="0" indent="0" algn="{}"><a:buNone/><a:defRPr sz="{}"><a:solidFill><a:schemeClr val="tx1"/>'
             '</a:solidFill><a:latin typeface="+{}-lt"/><a:ea typeface="+{}-ea"/></a:defRPr></a:lvl1pPr>')
    return (f'{_HEAD}<p:sldMaster {_SPACES}><p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill>'
            f'<a:effectLst/></p:bgPr></p:bg><p:spTree>{_GROUP}{_title(_box(40, 14, 1200, 62))}</p:spTree></p:cSld>{colours}'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles>'
            f'<p:titleStyle>{level.format("l", 2800, "mj", "mj")}</p:titleStyle>'
            f'<p:bodyStyle>{level.format("l", 2000, "mn", "mn")}</p:bodyStyle>'
            f'<p:otherStyle>{level.format("l", 1800, "mn", "mn")}</p:otherStyle></p:txStyles></p:sldMaster>')


def write(path, slides, was=False):
    """slides: [[Picture, ...], ...].  The file has its name only when it is whole.  -> what it is
    called; was: see give_name(), False: what is there when this is called"""
    was = there_now(path) if was is False else was
    folder, _name = os.path.split(os.path.abspath(path))
    part = os.path.join(folder, f'.hv-slides-{uuid.uuid4().hex[:12]}.pptx')
    try:
        with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED) as z:
            _fill(z, slides)
        return give_name(part, str(path), was)
    except BaseException as exc:
        exc.left = take_away(part)              # its path, if another program does not let go of it
        raise


def _fill(z, slides):
    n = len(slides)
    parts = [('presentation', 'presentation.main'), ('slideMasters/slideMaster1', 'slideMaster'),
             ('slideLayouts/slideLayout1', 'slideLayout'), *((f'slides/slide{i + 1}', 'slide') for i in range(n))]
    z.writestr('[Content_Types].xml', (
        _HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
        'ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
        + ''.join(f'<Override PartName="/ppt/{name}.xml" ContentType="{_TYPE}{kind}+xml"/>' for name, kind in parts)
        + '<Override PartName="/ppt/theme/theme1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>'))
    z.writestr('_rels/.rels', _relations([('rId1', 'officeDocument', 'ppt/presentation.xml')]))
    z.writestr('ppt/presentation.xml', (
        f'{_HEAD}<p:presentation {_SPACES}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/>'
        '</p:sldMasterIdLst><p:sldIdLst>' + ''.join(f'<p:sldId id="{256 + i}" r:id="rId{i + 3}"/>' for i in range(n))
        + f'</p:sldIdLst><p:sldSz cx="{WIDTH * _EMU}" cy="{HEIGHT * _EMU}"/><p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>'))
    z.writestr('ppt/_rels/presentation.xml.rels', _relations(
        [('rId1', 'slideMaster', 'slideMasters/slideMaster1.xml'), ('rId2', 'theme', 'theme/theme1.xml')]
        + [(f'rId{i + 3}', 'slide', f'slides/slide{i + 1}.xml') for i in range(n)]))
    z.writestr('ppt/slideMasters/slideMaster1.xml', _master())
    z.writestr('ppt/slideMasters/_rels/slideMaster1.xml.rels', _relations(
        [('rId1', 'slideLayout', '../slideLayouts/slideLayout1.xml'), ('rId2', 'theme', '../theme/theme1.xml')]))
    z.writestr('ppt/slideLayouts/slideLayout1.xml', (
        f'{_HEAD}<p:sldLayout {_SPACES} type="titleOnly" preserve="1"><p:cSld name="Title and images"><p:spTree>'
        f'{_GROUP}{_title("")}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'))
    z.writestr('ppt/slideLayouts/_rels/slideLayout1.xml.rels', _relations(
        [('rId1', 'slideMaster', '../slideMasters/slideMaster1.xml')]))
    z.writestr('ppt/theme/theme1.xml', _theme())
    number = 0
    for i, pictures in enumerate(slides):
        links = [('rId1', 'slideLayout', '../slideLayouts/slideLayout1.xml')]
        for k, pic in enumerate(pictures):
            number += 1
            z.writestr(f'ppt/media/image{number}.png', pic.png, zipfile.ZIP_STORED)     # (compressed as it is)
            links.append((f'rId{k + 2}', 'image', f'../media/image{number}.png'))
        z.writestr(f'ppt/slides/slide{i + 1}.xml', _slide(pictures))
        z.writestr(f'ppt/slides/_rels/slide{i + 1}.xml.rels', _relations(links))
