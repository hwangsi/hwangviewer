# Hwang Viewer — Claude Code Context

## 현재 버전
v4.11.0 (2026-12-31) — 시리즈를 끌어다 패널에 놓기, `Pointer`(`Esc`), 휠로 탭이 바뀌지 않기. 그 전: v4.10.0 (2026-12-30) — 하위 컬렉션, 등록 폴더 안에 하위 폴더 만들기, 라이브러리 도움말, 여러 파일을 동시에 복사. 그 전: v4.9.6 (2026-12-29) — numpy가 프로세스마다 코어 수만큼 예약하던 메모리. 그 전: v4.9.5 (2026-12-29) — 같은 이름의 다른 환자 파일로 바뀐 폴더를 다시 열 때의 이름, 그리고 4.9.0부터 4.9.4까지 미뤄 둔 작은 결함: 가린 컬렉션의 사본만 쓰는 복사와 내보내기, 지워진 파일과 끊긴 폴더에서 열기, 초음파의 축척이 다른 영역, 화면 화소까지 잡는 끝점, 목록에서 뺀 폴더의 이름 지우기. 그 전: v4.9.4 (2026-12-28) — 고해상도 모니터: 화면의 화소만큼 그리는 영상, 이름을 가리지 않는 `∞`, 화면을 채우는 시작 창, 휠과 더블클릭, 여백 없는 `Copy Img`, 세로 모니터의 배치. 그 전: 4.x 마감은 v4.9.3 — 다른 모듈을 위한 확장 지점, 판을 고르는 빌드, 경계·네트워크 시험, 늦게 끝난 스캔이 지운 폴더를 되살리지 않기, 스캔에서 열지 못한 파일을 다음에 다시 읽기. 그 전: 이전 버전의 라이브러리를 이어받은 뒤 첫 스캔이 끝나기 전의 복사, 내보내기, 빼기는 v4.9.2, UID가 겹치는 자료(두 환자의 시리즈 UID가 같은 것, 한 스터디의 영상 UID가 모두 같은 것, 여러 환자의 파일이 섞인 스터디의 표시)는 v4.9.1, 저장되는 주석과 대표 영상, 다각형 ROI, 측정값 표는 v4.9.0, 초음파 익명화 사본(영상 바깥을 지우고 확인 창에서 본 것만)은 v4.8.1, 컬러 영상, 다중 프레임과 클립 재생, 초음파 거리는 v4.8.0, 스터디 목록·폴더 계층·색인 내보내기/가져오기·뷰어 스터디 탭은 v4.3.0, 컬렉션은 v4.4.0, 익명화 사본은 v4.5.0, 연구·교육 컬렉션(입력 칸, 진단 가리기, 검사 목록 저장)은 v4.6.0, 검사 내보내기(DICOMDIR, NIfTI)와 저장된 필터는 v4.7.0

버전과 개발 순서의 기준은 `docs/ROADMAP.md`다. `main` 계열 브랜치는 그 문서 8절의 **흐름 A(임상)** 를 맡는다: 모델 호출, 네트워크, 연구 모드 화면을 코어에 만들지 않고, 새 패키지를 넣지 않는다. 버전을 마치면 그 문서의 1절 표와 7절도 고친다. 바뀐 것은 `CHANGELOG.md`의 맨 위에 쓰고, `README.md`에서는 제목의 버전과 사용법을 고친다. 지금도 지켜야 할 주의 사항은 `CHANGELOG.md`에만 두지 말고 `README.md`의 그 기능 설명에도 쓴다

## 파일
- `dicom_viewer.py` : 메인 창과 뷰어 (7513 lines). `__main__`으로 실행되므로 다른 모듈이 여기서 import할 수 없음
- `hv_dicom.py` : Qt 없는 DICOM 헬퍼 (헤더·픽셀·프레임 읽기, W/L 적용, 썸네일, 두 점 사이의 축척, 후보 파일 수집, 태그 텍스트). 워커 프로세스가 import하는 모듈
- `hv_jpeg.py` : 8비트 JPEG를 Qt로 푸는 pydicom 해독기 (Qt 사용, 뷰어 프로세스 전용. 워커는 pylibjpeg를 그대로 쓴다)
- `hv_library.py` : 스터디 라이브러리 색인 (SQLite, Qt 없음)
- `hv_collection.py` : 컬렉션 폴더 — 이름 규칙, `collection.json`, 용도별 입력 칸의 정의(`FIELDS`), 복사 (Qt·DB 없음)
- `hv_anonymize.py` : 익명화 사본 — PS3.15 표, 데이터셋 정리, 글자 찍힌 영상 거르기, 초음파 화면에서 영상 바깥 지우기, 남은 정보 검사 (Qt·DB 없음, 워커에서 실행)
- `hv_export.py` : 검사 내보내기 — DICOMDIR 폴더(목록 파일을 직접 쓴다), NIfTI 폴더와 `series.csv` (Qt·DB 없음, 읽고 쓰는 부분은 워커에서 실행)
- `hv_nifti.py` : 시리즈 하나를 NIfTI-1 볼륨으로 (Qt·DB 없음, 워커에서 실행)
- `hv_marks.py` : 영상의 주석과 대표 표시 — 형식, 병합, 컬렉션 안의 파일, 거리와 ROI 계산 (Qt·DB 없음)
- `hv_xlsx.py` : 표 하나를 `.xlsx`로 (표준 라이브러리만 사용; 글자는 글자 칸, 수는 숫자 칸이라 Excel이 번호를 바꾸지 않음)와 CSV 칸 다듬기(`csv_cell`). 연결표, 검사 목록, 측정값에 사용
- `hv_library_ui.py` : 라이브러리 화면 (`LibraryPage`, `LibraryScanner`, `CollectionCopier`, 문자열 표 `STRINGS`)
- `hv_review_ui.py` : 초음파 익명화 사본을 만들기 전에 지운 결과를 보여 주고 확인받는 창 (`ReviewDialog`)
- `hv_help.py` : 도움말 창 (`HelpWindow`)과 그 글. 라이브러리와 뷰어의 두 쪽, 줄마다 다섯 언어가 함께 있다 (Qt 사용)
- `hv_extend.py` : 다른 모듈(5.0의 연구 모듈)이 뷰어에 기능을 더하는 확장 지점 (`Host`, `Study`, `View`, `Layers`; Qt 사용, 뷰어 프로세스 전용)
- `tests/` : `python -m unittest discover -s tests` — 합성 DICOM만 사용 (`tests/make_dicom.py`). `test_library.py`(색인), `test_library_ui.py`(라이브러리 화면), `test_collections.py` / `test_collections_ui.py`(컬렉션; 휴지통은 `page._trash`를 바꿔 끼우고 저장 위치는 임시 폴더를 넘긴다 — 실제 휴지통·문서 폴더를 건드리지 말 것), `test_subcollections.py`(하위 컬렉션과 등록 폴더 안에 만든 폴더: 색인과 화면), `test_help.py`(도움말이 다섯 언어에서 빠짐없는지, 도움말의 키가 실제 메뉴와 같은지, 보고 있는 화면의 것이 열리는지), `test_anonymize.py`(파일 하나의 익명화), `test_anon_collections.py`(익명화 컬렉션과 연결표), `test_fields.py`(연구·교육 컬렉션의 입력 칸: 병합, 색인, 익명화 사본으로 옮기기, 화면, 진단 가리기), `test_nifti.py`(볼륨의 위치·값·확산 정보·빼는 이유; 결과를 시험 안의 작은 해석기로 읽는다), `test_export.py`(DICOMDIR과 NIfTI 폴더, 워커, 중지·오류), `test_export_ui.py`(내보내기 창과 메뉴; `export_home`을 임시 폴더로 정해 둔다), `test_workers.py`(강제 종료 뒤 워커가 끝나는지), `test_viewer_tabs.py`(실제 메인 창의 탭; `LOCALAPPDATA`/`APPDATA`를 임시 폴더로 돌려 놓고 띄움), `test_ultrasound.py`(색 공간, 프레임, 썸네일, 거리; Qt 없음), `test_jpeg.py`(Qt 해독기: 색 판정마다 pylibjpeg와 비교), `test_review_ui.py`(초음파 확인 창과 그 앞뒤의 복사), `test_clips.py`(실제 메인 창: 화면·복사·저장한 그림의 색, 프레임 넘기기, 재생과 막대, 동기화), `test_marks.py`(주석의 계산·병합·색인·컬렉션·익명화 사본; Qt 없음), `test_annotations.py`(실제 메인 창에서 창 이벤트로 그리기, 다시 열기, 되돌리기, 대표 영상, 측정값 표), `test_extend.py`(확장 지점마다: 시험용 모듈 `fake_extension.py`를 실제 메인 창에 붙인다), `test_editions.py`(코어가 import하는 것, 네트워크, 연구 모듈이 없거나 깨졌을 때, spec의 판), `test_screen.py`(실제 메인 창: 배율, 여러 모니터, 탭의 글, 시작 크기; 복사한 그림은 `copied()`로 읽는다: Windows의 실제 창에서는 복사 직후 클립보드가 빈 그림으로 읽히는 때가 있다). 실제 창을 띄우는 시험은 `LocaleManager.instance()._lang`을 `ko`로 정해 PC의 언어에 매이지 않게 한다. 페이지, 창, 확인 창은 `qt_cleanup.py`의 `close_page`/`close_viewer`/`close_review`로 닫는다(`addCleanup`): 스레드가 끝나고 위젯이 실제로 지워진 뒤에 색인을 닫는다. 그렇지 않으면 남은 타이머가 다음 시험 도중에 지워진 색인을 열다가 프로세스 전체가 중단된다. 기다릴 때는 `time.sleep`이나 새 고리를 만들지 말고 `qt_wait.py`를 쓴다(`Waits`): `pump(초)`는 할 일이 남아 있지 않으면 곧바로 돌아온다. 할 일이란 도는 스레드, 풀에 맡긴 읽기, 그 시간 안에 울릴 타이머(Qt 내부의 것과 `singleShot`까지)이고, 하나라도 남으면 적힌 시간까지 기다린다. offscreen이 아니면(`QT_QPA_PLATFORM=windows`) 언제나 적힌 시간을 다 쓴다. Windows의 offscreen은 글꼴을 찾지 못해 글자마다 넓은 상자로 재므로, 여기서 `QT_QPA_FONTDIR`을 Windows의 글꼴 폴더로 정한다(`QApplication`을 만들기 전에 import할 것). 시험이 끝내지 않는 `Future()`는 세지 않는다. 최상위 창 아래에 있지 않은(부모가 없는) `QTimer`는 보지 못한다: 프로그램에 그런 타이머를 만들면 여기도 고칠 것. 준비 단계에서는 목록의 70 ms 타이머를 건너뛴다(`at_once`, `show_now`). 시험은 **한 번에 하나만**, 한 프로세스로 돌린다
- `README.md` / `CHANGELOG.md` : 받기와 사용법 / 버전별 변경 사항 (새 버전이 위)
- `docs/ROADMAP.md` : 개발 로드맵 (버전별 범위와 완료 기준, 임상·연구 두 흐름의 분담)
- `docs/REGRESSION.md` : 배포 전에 Windows EXE로 확인하는 회귀 점검표와 버전별 숫자. 자료는 `python tests/make_dicom.py <폴더>`(`write_demo`)로 만든다: 표의 검사와 장수가 바뀌면 같이 고칠 것
- `HwangViewer.spec` : PyInstaller 빌드 스펙 (`HWANG_BUILD_MODE=onedir`이면 폴더형 빌드, `HWANG_EDITION=research`이면 연구판)
- `build.bat` : 가상환경 생성 + 의존성 설치 + PyInstaller 빌드 자동화 (`build.bat onedir`, `build.bat research`; 순서 상관없이 같이 쓸 수 있고, 모르는 말이면 아무것도 하지 않고 멈춘다)
- `.gitattributes` : `*.bat`를 항상 CRLF로 체크아웃 (cmd의 LF 라벨 파싱 문제 방지)

## 타이머 출력 예시
```
[TIMER] 1단계 헤더 스캔:     0.420s  (320개 파일, 320개 성공)
[TIMER] 2단계 시리즈 그룹:   0.003s  (8개 시리즈)
[TIMER] 3단계 썸네일 생성:   2.150s  (8개 시리즈, 평균 0.269s/시리즈)
[TIMER] 4단계 패널 로드:     0.380s
[TIMER] ─────────────────────────────────────────
[TIMER] 전체 로딩:           2.953s  (총 320개 파일, 8시리즈)
```

## 로딩 파이프라인 (`_load_path` → `_load_candidates` → `_load_into_tab`, ~line 6346)

`_load_path(path)`는 0단계(후보 수집)만 하고 `_load_candidates(candidates, cache_key, source)`가 재진입을 막은 뒤 `_load_into_tab`에서 1~4단계를 돈다.
1단계(헤더 스캔)가 성공한 뒤에야 들어갈 탭을 정하고 화면을 바꾼다 — 그때까지 사용자는 보던 화면을 그대로 본다. `source`가 이미 열린 탭과 같고 파일도 그대로이면(`_as_they_are`) 다시 읽지 않고 그 탭으로 간다.
라이브러리에서 스터디를 열 때는 색인이 준 파일 목록으로 `_load_candidates`를 바로 부른다 (0단계 없음).

### 0단계 — 후보 파일 수집 (`_collect_dicom_candidates`, hv_dicom.py:641)
- `os.walk` 한 번으로 수집, 확장자는 대소문자 무시 비교
  - 예전 `rglob("*.dcm") + rglob("*.DCM")`는 Windows(대소문자 무시 glob)에서 모든 파일을 두 번 잡았음 → 스캔 2배 + 슬라이스 중복
- `.dcm`이 있으면 `.dcm`만, 없으면 `_NON_DICOM_EXTS`/`_NON_DICOM_NAMES`(exe, dll, inf, html, DICOMDIR 등)를 뺀 전체
- 점(.)으로 시작하는 파일 제외

### 1단계 — 헤더 스캔 (`_scan_headers`, line 5811)
- 워커 풀(`_get_pool`, line 88)에 배치 단위(4~64개)로 제출, 결과는 입력(경로 정렬) 순서 유지
- `_read_dicom_header()`가 `_is_image_header()`로 비DICOM/DICOMDIR 거부 (force=True가 아무 파일이나 읽어버리는 문제)
- 8개 이하 파일, 또는 워커가 안 떠 있는데 100개 미만이면 메인 프로세스에서 직접 읽음
- 풀이 깨지면(`BrokenProcessPool` 등) 버리고 메인 프로세스로 대체
- 헤더 캐시 (`_header_cache`): 키는 폴더 경로, 라이브러리에서 연 스터디는 `study:<uid>@<root_id>`. 최근 6개만 유지 (LRU, `_HEADER_CACHE_MAX`). 값은 (`_as_they_are`, 헤더)이고 **파일마다 경로, 크기, 수정 시각이 모두 같을 때만** 쓴다. 화소는 언제나 디스크에서 읽으므로, 경로만 보면(v4.9.4까지) 같은 이름의 다른 환자 파일로 바뀐 폴더에서 새 영상 위에 앞 환자의 이름과 주석이 나온다. `_as_they_are`는 **헤더를 읽기 전에** 부른다: 읽는 도중에 바뀐 파일을 다음에 다시 읽게. 크기와 시각까지 같은 것과, 다시 열지 않고 열어 둔 탭에서 넘기기만 하는 것은 알아보지 못한다

### 2단계 — 시리즈 그룹핑 ✅ 빠름
- (StudyInstanceUID, SeriesInstanceUID) 기준 그룹핑 + InstanceNumber 정렬. UID가 하나라도 없으면 폴더도 함께 본다(라이브러리와 같다). 두 환자의 UID가 모두 같은 자료가 있으므로(아래 "색인") 먼저 `hv_library.tell_apart`가 함께 연 파일을 검사마다 환자로 나누고 그 답(`ds.whose`: 검사, 환자의 번호, 확실한지)도 기준에 넣는다: **한 시리즈에는 한 환자만 있다.** 목록의 줄, 탭의 이름, DWI의 표가 이 전제를 쓴다. **누구의 것인지는 열 때 여기서 한 번만 정하고, 시리즈, ROI(`one_study`), 주석의 키(`_shared`)가 모두 그 답을 쓴다.** 따로 비교하는 곳을 만들지 말 것: 세 곳이 다르게 판단했을 때 한 환자의 측정값이 다른 환자의 이름으로 표에 들어갔다. 번호(ID)가 같으면 이름의 표기가 달라도 한 환자이고, 번호가 없으면 이름이 같아야 한다(생년월일이 같은 것은 근거가 아니다: 쌍둥이). `PatientIdentityRemoved`가 다르면 다른 사람이다. 아무것도 적히지 않은 파일은 그 검사에 환자가 하나면 그 환자의 것이고, 여럿이면 따로 두며 `sure`가 거짓이다. 다중 프레임 파일은 `images_of()`로 프레임마다 한 항목으로 펼친다 (아래 "다중 프레임과 클립")

### 3단계 — 썸네일 생성 (`_make_thumbnails`, line 5847) ✅ 병렬
- 워커 풀에서 `_thumbnail()`(hv_dicom.py:520)이 가운데 영상(클립이면 가운데 프레임)을 디코딩해 `(폭, 높이, bytes)` 반환. 컬러면 화소당 3바이트, 아니면 1바이트
- QPixmap 변환(`_thumb_pixmap`, `hv_library_ui.as_image`)만 메인 스레드

### 4단계 — 패널 로드
- 시리즈 수에 따라 자동 레이아웃 선택 (1x1, 1x2, 2x2, 2x3, 3x3 등. 창이 세로로 길면 둘은 2x1, 5~6개는 3x2: `_auto_pick_layout`이 패널이 아니라 창의 크기로 정한다 — 새 탭의 패널은 아직 크기가 없다)
- 사이드바에 썸네일 + 시리즈 목록 채우기
- `ViewerGrid.load_multi_series()` 호출

## 워커 풀 수명
- 워커 수: `max(2, min(cpu_count, 8))` (Windows는 61개 초과 시 ValueError, 워커당 ~50-100 MB)
- 미리 띄우는 시점: 앱 시작 0.5초 후, Open 대화상자 열 때, 창 위로 드래그 들어올 때 (`_ensure_pool_warm`, 백그라운드 스레드)
- 180초 이상 안 쓰면 종료 (`_trim_idle_pool`, 30초마다 확인) → 판독 중에는 메모리 반환
- 종료 시 `aboutToQuit` → `_shutdown_pools()`
- `OPENBLAS_NUM_THREADS=1`은 numpy를 import하기 전에 정한다(`dicom_viewer.py`의 첫머리; 워커는 물려받는다). numpy의 OpenBLAS는 프로세스마다 논리 코어 하나에 32 MB를 예약한다: 20코어 노트북에서 EXE 전체가 5.9 GB였고 지금은 0.4 GB다. 작업 관리자의 '메모리'에는 거의 나오지 않고 '커밋'에 나온다. 뷰어의 행렬 계산은 3×3과 4×4뿐이라 스레드가 필요 없다. 이 줄보다 위에서 numpy를 쓰는 것을 import하지 말 것
- 강제 종료되면 워커가 스스로 끝난다 (`hv_dicom._end_with_parent`, 풀의 initializer). 그렇지 않으면 워커가 끝없이 일을 기다려 EXE가 잠기고 `_MEI` 폴더도 남는다. 쓰던 파일은 도중에 끊기므로, 워커가 쓰는 것은 다 됐는지 알아볼 수 있어야 한다 (임시 이름으로 쓰고 바꾸기, 맨 나중에 쓰는 `DICOMDIR`)

## 스크롤 미리읽기 (DicomPanel)
- `_render()` 성공 후 `_request_prefetch()` → 이벤트 루프가 비면 `_schedule_prefetch()` (line 2072)
- 진행 방향으로 4장, 반대로 2장 (로드 직후 첫 렌더는 ±1장만), DWI b-value 필터 순서 존중
- `ThreadPoolExecutor`(2~4 스레드). openjpeg, pylibjpeg-libjpeg, RLE는 푸는 동안 GIL을 놓지 않는다 (놓는다고 적혀 있었지만 노트북에서 재 보니 아니었다). 낱장을 넘길 때는 괜찮지만 클립은 창이 멈추므로 `_read_ahead`가 나눈다 (아래 "재생")
- 캐시: 패널당 40장 또는 192 MB, 현재 슬라이스에서 먼 것부터 제거 (`_cache_put`, `_trim_cache`). 재생 중에는 앞으로 8장(`_PREFETCH_PLAYING`)을 미리 읽고, 미리 읽어 둔 프레임도 이 한도에 넣어 센다
- `self.series`를 바꾸는 곳에서는 반드시 `_reset_pixel_cache()` 호출 (진행 중 prefetch 취소)

## 화면의 배율 (v4.9.4)

- **자리는 논리 화소, 그림은 화면의 화소.** `_make_display`는 영상을 한 번에 `_disp_size` × 배율로 줄이고 `setDevicePixelRatio`를 건다. `_disp_pix.width()`는 화면의 화소이므로 **자리를 셈할 때는 언제나 `_disp_size`를 쓸 것.** 많이 확대한 영상은 `_DRAWN_MAX`에서 멈춘다(그때만 부드럽게 늘려 그린다)
- 125%와 150%에서는 논리 화소의 경계가 화면 화소의 사이에 온다. 그림을 놓는 자리와 자르는 틀을 `_in_pixels`로 화면 화소에 맞추지 않으면 영상의 한 줄이 빠진다
- 배율이 다른 모니터로 옮기면 `event()`가 `DevicePixelRatioChange`를 받아 다시 만든다
- 복사한 그림의 크기는 화면의 화소다. `grab_active`(Copy Img, Save Img)는 `worth_copying()`만 잘라 준다: 글자나 주석이 있으면 그것이 놓이는 `letterbox()`, 없으면 그 안에서 보이는 영상. 검은 화소를 보고 자르지 않는다(영상의 것일 수 있다). `_AreaSelector`가 보이는 크기와 잘라 내는 자리는 모두 `in_picture()`에서 나온다. 패널은 배경을 비워 두고(뒤의 검은 판이 비친다) `grab()`은 그 자리를 투명하게 남기므로, 복사할 그림은 검은 바탕에 다시 그린다
- 마우스의 자리는 주석에서 `event.position()`(QPointF)으로 다룬다. `event.pos()`는 논리 화소로 잘려, 200%에서는 두 화소, 줄여 보는 큰 영상에서는 여러 mm 단위로 잡힌다. 글 상자의 자리와 확장 지점의 그림 층은 정수(`toPoint()`)다
- `∞`(`SyncBadge`)는 왼쪽 위 글자의 아래에 있고 글자와 같이 감춰지며, 그림을 만들 때(`capture`)는 빠진다
- 모서리의 글은 영상마다 한 번만 만든다(`_corner_text`). 태그를 읽는 데 드는 시간이 그림을 그리는 만큼이어서, 여러 패널을 묶어 넘길 때 바로 느려진다. `build_overlay`를 넘길 때마다 부르는 곳을 만들지 말 것. 헤더의 값을 바꿨으면 `load_series`로 다시 실어야 새 글이 나온다(`_reset_pixel_cache`가 지운다)
- **첫 크기는 창의 최소 높이보다 커야 한다**: 최대화하는 도중에 툴바가 채워지며 최소 높이가 늘면, Qt는 옛 크기를 기준으로 창을 최소 높이까지 줄인다(화면 높이가 논리 화소로 870쯤보다 낮을 때). 최소 높이를 늘리는 것을 넣으면 여기를 볼 것
- 휠은 밀리면 한 이벤트로 합쳐져 온다. `angleDelta`를 120으로 나눈 만큼 넘긴다. 120보다 작은 것(터치패드)은 전처럼 하나로 센다
- 여기의 시험은 `test_screen.py`이고 Mac에서도 배율을 흉내 낸다. 두 모니터는 offscreen의 `configfile`로 흉내 낼 수 있다. **배포 전에는 노트북(200%)과 데스크탑(150% 두 대)에서 같은 EXE를 모두 확인한다**

## 컬러, 다중 프레임과 클립 (v4.8)

### 화소 (`hv_dicom.py`)
- `_read_pixel_array`가 돌려주는 것은 둘 중 하나다: 회색은 rescale을 적용한 float32 (행, 열), 컬러는 uint8 (행, 열, 3) RGB. 화면에는 `windowed()`를 거친 것이 나간다. **화소를 새로 쓰는 코드는 두 경우를 모두 다뤄야 한다.** 숫자가 필요하면 `luminance()`(ROI 통계가 쓴다)
- RGB와 YBR의 변환은 pydicom이 한다. 팔레트는 `_palette`의 표로 우리가 바꾼다. 8비트보다 깊은 컬러는 8비트로 줄이고, pydicom이 바꾸지 않는 `YBR_PARTIAL_*`은 밝기만 회색으로 보인다
- 컬러의 W/L은 `AS_STORED`(127.5, 255)에서 시작하고 그때는 값을 건드리지 않는다. 회색 8비트 초음파도 같다. 회색과 컬러가 섞인 시리즈에서는 W/L이 회색 영상에만 걸린다 (`_window_applies`)
- **JPEG (`hv_jpeg.py`)**: 뷰어 프로세스에서는 pydicom의 JPEG Baseline/Extended 해독기를 `decode_frame`으로 바꿔 끼운다 (`DicomViewer.__init__` → `install()`). pylibjpeg는 노트북에서 1280×1024 한 장에 0.1초가 걸리고 그동안 GIL을 잡고 있다
  - Qt(libjpeg-turbo)는 색을 스스로 정한다. 그래서 `_look_at`으로 파일의 표시(JFIF, Adobe)를 읽어 pydicom의 판정과 같을 때만 맡긴다. 표시가 없는 RGB는 Adobe 표시를 끼워 넣어 알려 준다. 서로 어긋나는 파일, 12비트, 잘린 파일은 pylibjpeg로 간다 — 잘린 파일을 Qt에 주면 나머지를 회색으로 채우고 성공했다고 한다
  - 값은 pylibjpeg와 조금 다르다: 대개 3 이하(반올림)이고, 색을 줄여 저장한 컬러(4:2:2, 4:2:0)는 색 경계에서 수십까지 다르다(줄인 색을 되살리는 계산이 다르다). 위치와 밝기는 거의 같다. 워커에서 만드는 NIfTI와 첫 썸네일은 pylibjpeg의 값이다
  - 손상된 JPEG에서는 두 해독기의 그림이 전혀 다를 수 있다. 어느 프로세스에서 읽든 같아야 하는 것은 `_read_pixel_array(…, without_qt=True)`로 읽는다 (익명화의 `_stored`). `install()`은 pylibjpeg를 지우지 않고 `hv_jpeg` 뒤에 둔다
  - Pillow가 깔린 환경에서는 pydicom이 Pillow의 해독기를 먼저 쓴다: `hv_jpeg`가 쓰이지 않고 그 시험들이 실패한다. 배포본에는 Pillow가 없다
- MPEG-2, H.264, H.265는 디코더가 없다 (`is_video` → 패널에 `panel_video`). 그 밖에 읽지 못한 영상은 `panel_unreadable`

### 프레임
- 시리즈 목록 `[(경로, 헤더), …]`에 프레임 하나가 한 항목으로 들어간다. 헤더 자리에는 `Frame`이 온다: 그 프레임의 값(위치, 간격, W/L, rescale, b-value)이 있으면 그것을, 없으면 파일의 값을 준다. pydicom `Dataset`이 아니므로 `get`, `in`, 속성 읽기, `data_element`만 된다
- **경로는 이제 영상 하나를 가리키지 못한다.** 영상이나 프레임을 가리키는 키는 `image_key()`(`경로`, 다중 프레임은 `경로#프레임`), 화소를 읽을 때는 `_pixel_args()`를 쓴다
- **클립** = 프레임마다 위치도 b-value도 다르지 않은 다중 프레임 파일(`is_clip`). 하나라도 다르면(enhanced CT·MR) 슬라이스 더미이고, 이때는 보통 시리즈와 똑같이 동작한다
- "영상"은 낱장 하나 또는 클립 하나다. `Img n / N`, 사이드바의 장수, `PgUp`/`PgDn`은 영상을 세고, 휠과 방향키는 프레임을 센다 (`_starts`, `_image_no`, `_index_after`). `self.series`를 바꾸면 `_index_images()`도 부를 것
- 한 프레임만 읽는 길: 헤더를 읽을 때 화소 항목의 위치를 `ds.pixels_at`에 적어 두고, `Frame.source`(압축 방식, 위치, 화소 옵션, 팔레트, rescale)를 넘겨 헤더를 다시 읽지 않는다. 프레임 4,725장짜리 파일은 헤더를 읽는 데만 1.9초가 걸리기 때문이다. 그 자리에 화소 항목이 없으면(deflated, 그 사이 바뀐 파일) pydicom으로 처음부터 읽는다
- 이상한 헤더 때문에 파일이 목록에서 빠지면 안 된다: `images_of`는 예외가 나면 파일을 낱장 하나로 돌려준다

### 재생 (`_ClipPlayer`, `_ClipBar`)
- **디코딩이 끝난 프레임만 보여 준다** (`is_ready`) → 재생 때문에 창이 멈추지 않는다. 그리기가 늦으면 프레임을 건너뛰어 속도를 지키고, 디코딩이 늦으면 느리게 모두 보여 준다. 속도는 파일의 값, 없으면 초당 15장
- 미리읽기는 `_read_ahead`: 보통은 스레드, 느린 압축(`is_slow`: 비압축과 Qt가 푸는 JPEG가 아닌 것)의 클립은 떠 있는 워커 풀에 맡긴다. 풀은 3분 쉬면 꺼지므로 읽을 것이 있을 때마다 여기서 띄운다: 재생은 `start()` 말고도 탭으로 돌아올 때(`release`) 이어진다. 막 띄운 풀이 일하기까지는 노트북에서 2초쯤 걸린다. 워커가 죽었으면 풀을 버리고 스레드로 이어 간다
- `on`은 사용자가 켰다는 뜻이고, `hold(이유)`/`release(이유)`는 잠깐 멈추는 것이다: 막대 끌기(`seek`), 그림 복사(`capture`), 다른 탭이나 라이브러리에 가려진 동안(`hideEvent`). 손으로 프레임을 넘기면 꺼진다. `PgUp`/`PgDn`은 재생을 이어 간다
- 막대는 `letterbox()` 아래쪽 가운데에 있고 정보 표시(`T`)를 따른다. 좁은 패널에서는 모서리 글자의 옆이나 위로 비킨다 (`bottom_text`). `P`로 옮길 때는 글자와 함께 제자리에 있는 것이 맞다 (영상 안에서 보는 곳이 바뀌는 것이다). 화면을 그림으로 만드는 코드는 그 앞뒤로 `capture(True)`/`capture(False)`를 부를 것 (막대가 그림에 들어가지 않게). 파일로 저장하는 것은 `_save_picture` 하나를 거친다: 쓸 수 없는 형식이나 쓰기 실패를 알리고, 같은 이름의 파일은 다 쓴 뒤에만 바꾼다 (`QSaveFile`)
- `S`는 활성 패널, 동기화 그룹에 들었으면 그 그룹 전체

### 거리 (`scale_between`)
- 두 점마다 축척을 묻는다. 거리는 **두 끝점**, ROI는 둘레 상자의 네 모서리를 넘긴다 (끝점 대신 상자의 모서리 둘을 넘기면 선의 방향에 따라 축척이 다른 영역을 지나친다). 선이 지나가는 영역과 상자가 품은 영역도 본다: `_pieces`가 선이나 상자를 영역의 경계로 자르고(폭이 없는 상자도 한 조각이다), 조각마다 그 자리에 보이는 영역(`shown`: 우선순위가 높은 것)의 축척이 모두 같아야 한다. 영역이 없는 자리(영역 사이의 틈)를 지나는 것은 괜찮다. `SequenceOfUltrasoundRegions`가 있으면 `PixelSpacing`은 보지 않는다. 두 점이 단위가 cm인 같은 2D 영역(RegionSpatialFormat 1) 안에 있어야 하고, 겹친 영역은 우선순위 비트로 고르며, 같은 우선순위끼리 축척이 다르면 모르는 것으로 한다
- 영역이 하나라도 영상 밖으로 나가면(끝 좌표가 행·열 수보다 크면) 모두 믿지 않는다: 보낼 때 줄이거나 자른 영상에 원래 크기의 좌표가 남은 것이다. pydicom의 공개 견본 `examples_ybr_color.dcm`(320×240에 640×480의 영역)이 그렇다. 줄였는데도 영역이 영상 안에 드는 파일은 알아볼 방법이 없다
- `(None, None)`이면 화면은 px다. **확실하지 않을 때 mm를 내주는 쪽으로 고치지 말 것**

## 주석과 대표 영상 (v4.9)

주석 하나, 대표 표시 하나가 **mark** 하나다: `hv_marks.py` 첫머리에 적은 dict이고, 뷰어(`_Marks`), 색인(`mark` 표), 컬렉션의 파일에서 모두 같은 모양이다.

### 규칙 (`hv_marks.py`)
- **영상에 붙는다.** (SOP Instance UID, 프레임)으로 찾는다: 다중 프레임이면 1부터, 낱장이면 0. 패널, 탭, 폴더, 컬렉션마다 따로가 아니다. 그런데 모든 파일에 같은 UID를 넣는 익명화 프로그램이 있어 두 환자의 영상이 같은 UID를 가질 수 있다. 그래서 `belongs`가 스터디도 본다: 헤더에 Study UID가 있으면 같아야 하고, 없으면 라이브러리가 지어 준 이름(`x…`)이 바뀌었을 수 있으므로 진짜 UID가 붙은 주석만 빼고 받는다. `Library.marks_on`은 거르지 않고 준다. UID가 없는 파일과, 한 스터디 안에서 다른 영상과 UID가 같은 파일(`shared_uids`)은 `x-` + 크기와 처음·마지막 1 MB의 해시(`content_id`). 이런 파일은 파일을 읽어야 알아보므로, 그런 주석이 하나라도 있을 때만 읽는다 (`marks_by_content`; 뷰어는 `_Marks._read_ids`가 여덟 개씩). 내용이 완전히 같은 파일(익명화 자료의 빈 슬라이스)은 주석도 같이 갖는다
- 점은 [행, 열]이고 **첫 화소의 바깥 모서리에서** 센다. 화소의 중심이 .5다. DICOM 좌표(중심이 정수)로 바꿀 때 0.5를 빼고 더한다 (`_with_copies`). ROI에 드는 화소는 중심이 안에 든 화소이고(`inside`), 면적은 그 화소들의 면적이다. v4.8.1까지 타원은 반 화소 어긋나 있었다
- 재기 전에 점을 1/100 화소로 반올림한다(`rounded`) → 저장된 점으로 다시 재도 `value`가 같다. **화면의 글(`lines`)과 표(`cells`)는 모두 `value`에서 나온다.** 한쪽만 따로 계산하지 말 것
- 병합은 id마다 `changed`(ms)가 늦은 쪽이다. 지우기도 변경이다(`deleted: true`; 표에서는 `type=''`). 그래서 합치는 순서와 상관이 없다. `stamp(old)`는 언제나 옛것보다 늦다. 사용자가 지금 한 일은 다른 PC의 시계가 빨랐어도 이긴다 (`put_marks(…, now=True)`)
- 대표 표시의 id는 스터디와 영상에서 나온다(지어 준 이름은 빼고) → 두 PC에서 표시해도 하나다
- 모르는 종류와 키는 그대로 둔다 (더 새로운 버전). 파일에서 읽은 것은 `clean`을 거친다. 종류를 늘리면 `_POINTS`, `lines`, `cells`, `_MARK_COLOURS`, `lib_ms_<종류>`를 같이 고칠 것

### 저장 (`Library`)
- `mark`와 `anon_mark`는 사용자가 만든 것이라 `_INDEX_TABLES`에 넣지 않는다. 지우는 곳은 `wipe`뿐이다. 이 표를 모르는 v4.8.1이 열어도 남는다
- 컬렉션: `annotations/<Study UID 해시 20>.json`, 주석이 있는 스터디마다 하나 (`_sync_marks`; `sync_collection`의 끝에서). `meta`의 `marks:<id>`에 파일의 크기·수정 시각과 색인 쪽의 (개수, `changed`의 합)을 적어 두고 어느 쪽이든 바뀐 것만 읽는다
  - **모두 읽은 뒤에 쓴다.** 쓸 수 없는 공유 폴더에서도 남이 그린 것은 들어와야 한다. 그래서 `collection.json`을 쓰지 못했을 때도 부른다(`finally`)
  - 우리 파일이 아닌 것(형식이나 이름이 다른 것)과 이 컬렉션에 없는 스터디의 파일은 읽지도 지우지도 않는다. 사용자가 뺄 때 `trash_list`가 휴지통으로 보낸다. 폴더를 손으로 지웠거나 v4.8.1에서 뺀 스터디의 것은 남아 있다가 다시 넣으면 이어진다. 읽을 수 없는 것은 `.damaged-<시각>`으로 옮긴다
  - 다른 PC의 것이 들어오면 `marks_in`이 올라가고, `LibraryPage.reload`가 이를 보고 `marks_changed`를 보낸다 → 뷰어가 다시 읽는다 (`_reload_marks`)
- 익명화 사본 (`_carry_marks`): `for_a_copy`가 고른 것만, 새 id로. 숫자와, 글자 주석의 `text`(검사한 것)뿐이다. 다른 종류의 `text`나 `value`의 모르는 키, 모르는 단위는 손으로 고친 파일이나 더 새로운 버전에서 온 것이고 누구인지 적혀 있을 수 있다. 종류나 값을 늘리면 `_VALUES`를 고치고, 글자가 들어가면 검사도 넣을 것. 사본에 들어간 영상의 것만 옮긴다. 하나마다 한 번만이다(`anon_mark`에 원본의 id) — 사본에서 지운 것이 되살아나면 안 된다. 글은 `_look_for_identity`로 검사하고 걸리면 두고 와서 `held_back`에 `annotation`으로 알린다
  - **몇 장의 헤더만으로는 누구의 것인지 모른다**: 이름이 그 파일에만 비어 있거나, 로마자 표기, 예전 이름, 다른 번호가 한 장에만 있을 수 있고, 색인에는 이름이 한 가지 표기로만 있다. 이름을 찾는 곳은 모두 `Library._identities`의 답을 쓴다: 등록한 모든 폴더에서 그 검사의 파일을 **모두** 읽는다. 표본을 고르는 것으로 바꾸지 말 것: 마지막 장을 읽던 것(v4.10까지)과 표기마다 한 장을 읽던 것이 서로 다른 이름을 놓쳤다. 끊긴 폴더의 파일, 그 사이에 다른 검사의 것이 된 파일, 내용이 깨진 파일은 색인의 이름으로 하고, 그것도 없거나 넣는 폴더의 헤더를 하나도 읽지 못했으면 글을 모두 두고 온다. **폴더는 있는데 파일을 열지 못하면**(`_is_unopened`; `plan['unread']`) 두 번 더 읽어 보고, 그래도 안 되면 그 검사는 하나도 넣지 않는다(`R_UNREAD`): 잠깐 잠긴 파일은 복사할 때는 다시 읽히므로, 색인의 이름으로 하면 그 장에만 있는 표기가 빠진 채 모두 성공으로 끝난다. 이때 폴더를 저절로 다시 스캔하지 말 것: 잠깐 없던 파일이 목록에서 빠지면 거기에만 있던 이름을 모르게 된다. **그런 파일은 `meta`의 `unread:<Study UID>`에 적어 두고(`_note_unread`), 목록에서 빠졌다는 이유로 없던 것으로 치지 않는다**: 돌아와서 읽을 때까지(`_which`: 제자리의 같은 영상, 또는 다른 자리의 이름과 크기가 같은 파일) 글은 모두 두고 오고, 색인이 알던 이름은 헤더에서 계속 찾는다. 그 이름은 폴더를 목록에서 뺄 때 지우고 파일이 있었다는 것만 남긴다(`_keep_unread`). 넣는 폴더의 파일을 하나도 읽지 못했을 때도 같다: 다른 폴더의 파일을 읽을 수 있는 것은 근거가 되지 않는다. 마지막으로 워커가 쓰기 직전에 그 헤더의 것이 `plan['names']`에 모두 들어 있는지 본다(`_one_file`): 읽은 뒤에 바뀐 영상은 넣지 않고 글도 두고 온다. 누구인지 몰라서 두고 온 글은 적지 않으므로(`study_fields`, `anon_mark`) 다시 넣으면 다시 본다. 답은 둘이다: 사본의 헤더에서 찾을 것(`plan['names']`)은 환자의 것(`hva.patient_identifiers`)뿐이고(날짜나 의사까지 넣으면 다른 시리즈의 값으로 시리즈명이 지워진다), 글에서 찾을 것(`plan['typed']`)은 헤더의 모든 항목을 풀어야 해서 네 배가 걸리므로 글이 있을 때만 읽는다. 둘 다 그 검사의 첫 파일을 쓰기 전에 읽는다(번호를 주기 전이라 취소해도 남는 것이 없고, 나중에 취소해도 들어간 검사에는 글이 있다). 이미 모두 들어 있던 검사는 글을 옮길 때 읽고, 그때 취소하면 그 검사의 글은 적지 않고 다음으로 미룬다. `plan`의 `patients`에 넣지 말 것: `collection.json`에 적힌다
  - **새 UID를 붙이면 어느 파일에 그린 것인지 다시는 알 수 없다.** 그래서 옮기기 전에 `_is_on`이 그 UID를 가진 등록된 파일을 모두(목록에 나오지 않는 행까지) 원본과 비교하고, 거기 있는 사본이 그 원본의 것인지도 본다(전에 다른 폴더에서 넣은 것일 수 있다). 바이트가 아니라 화소, rescale, 축척을 비교한다(`hva.same_pixels`): 같은 검사를 두 번 받으면 헤더가 조금씩 다르다. 초음파 사본에서는 검은 화소를 지운 것으로 본다. 답이 셋이다: 다르면(`False`) 옮기지 않고 `anon_mark`에도 적는다(다른 쪽을 목록에서 빼고 다시 넣어도 옮겨지면 안 된다). 볼 수 없으면(`None`) 다음에 넣을 때 다시 본다. 둘 다 `unsure`로 알린다. 영상의 주석을 새 UID로 옮기는 길을 새로 만들면 여기를 거칠 것
- 확장 지점: 밖에서는 `Library.marks_of` / `put_marks`, 뷰어에서는 `win.marks.put`

### 뷰어
- `_Marks`(창 하나에 하나, `win.marks`)가 열린 영상의 것을 모두 갖고, 패널은 그리기만 한다. 바꾸는 길은 `put` 하나이고 바로 색인에 쓴다. 쓰지 못하면 `_unsaved`에 남겨 다음에 다시 쓴다. 라이브러리가 없으면 프로그램이 켜져 있는 동안만 남는다
- 다른 영상과 UID가 같은지는 `load`가 열 때마다 함께 연 것만 보고 정한다(`_shared`; 한 번 겹친 것은 창이 떠 있는 동안 겹친 것이다: 그 뒤에 하나만 열어도 프로그램을 다시 켤 때까지 그대로이고, 문서에 그렇게 적혀 있다). 한 장만 열면 알 수 없고, 그때 그린 것은 UID에 붙어서 모두 열었을 때 나오지 않는다. 그런 것의 수를 `load`가 돌려주고 상태줄에 나온다(`marks_unclear`). 시리즈와 번호까지 같아도 환자(`whose`; UID를 바꾸지 않은 외부 익명화 사본)나 검사일이 다르면 다른 영상이다. Study UID가 없으면 환자에 관해 적힌 것(`_who`; 읽을 수 없는 헤더는 그 파일 하나로 친다)도 글자까지 같아야 한다: 두 폴더는 두 검사라 `whose`의 번호가 겹치고, `ds.who`는 다듬은 값이라 `0012`와 `12`가 같다. **같은 환자라는 것은 같은 영상이라는 근거가 아니다**: 환자의 번호로 비교했을 때 다른 날에 잰 값이 이쪽 영상에 나왔다
- UID 없는 파일이 어느 스터디인지는 파일의 경로로 라이브러리에 묻는다 (`_study_of` → `Library.study_at`). 라이브러리에 없는 파일이면 `study`가 비어 있고, 등록한 뒤 다시 열 때 채운다 (`name_studies`)
- ROI와 다각형은 다른 b-value와 동기화 그룹의 패널에도 넣는다(`_with_copies`). 여러 패널이 같은 영상을 보이고 있어도 영상 하나에 하나다. **그룹에는 다른 환자의 패널도 있을 수 있다**(여러 환자를 한 폴더로 연 탭): b-value든 그룹이든 넣기 전에 `_Marks.one_study` 하나로 같은 검사인지 본다. `tell_apart`의 답(`whose`)이 같고 확실해야 하며, 검사일이 다르면 넣지 않는다. UID가 없는 파일은 라이브러리가 아는 검사나 같은 폴더로 본다. 넣지 않은 영상은 수를 상태줄에 알린다(`mark_left_out`). 한 패널에서 다른 패널의 영상으로 무엇을 저장하는 것을 만들면 여기를 거칠 것
- 그리는 중인 것은 `DicomPanel._drawing`에 있고 단추를 놓을 때 `put`한다. 그림을 새로 그릴 때마다 다시 재지 않는다 (끄는 동안의 거리만 예외). 그리는 도중에 이 패널의 영상이 바뀌면(동기화 그룹의 다른 패널을 넘길 때, 재생) `_render`가 `_drawing`을 버린다: 다른 영상에 저장되면 안 된다
- 한 영상의 주석은 언제나 id 순서(만든 순서)로 다룬다 (`_Marks.on`). 되살린 것이 맨 뒤로 가면 `Delete`가 엉뚱한 것을 지운다
- 되돌리기(`undo`)는 지금 탭의 영상에 한 일만이고, 어느 시리즈의 몇 번째 영상인지 알린다. 다각형을 그리는 중이면 마지막 점을 물린다
- 다각형은 두 가지로 그린다: 끌어서 따라 그리면 놓을 때 닫히고, 한 점씩 클릭하면 더블클릭, 첫 점, 우클릭, `Enter`로 닫는다. 도구를 고른 동안의 더블클릭은 1×1 전환이 아니다 (이어서 재는 두 번째 누르기가 더블클릭으로 온다)
- 도구를 고르지 않았을 때는 타원의 안쪽을 잡아도 옮겨지지만, 고른 동안에는 테두리만 잡힌다 (안에 또 그릴 수 있게)
- 대표 영상만 보기(`Shift+K`)는 활성 패널에 대표 영상의 목록을 시리즈처럼 싣는 것이다(`load_series(…, keys=True)`). 클립의 프레임은 `still()`로 낱장이 된다. W/L은 표시할 때의 것(`window`)이고 `_follow_window`가 영상마다 바꾼다. 이 목록에서는 b-value 필터와 위치 동기화를 만들지 않는다. `panel.keys`는 참·거짓이 아니라 들어오기 전의 모습(`view()`)이다: 같은 시리즈로 돌아가면 W/L, 확대, b-value 필터를 되돌린다(`look_as`)
- 진단을 가린 컬렉션에서 연 탭은 주석을 감춘 채로 연다. `T`로 나온다
- ★ KEY는 복사·저장한 그림에 들어가지 않는다 (`capture`)

### 도구와 화살표 (v4.11)
- 왼쪽 단추가 하는 일은 셋 가운데 하나다: 도구(`_annotation_tool`), Pan(`_pan_mode`), 둘 다 아닌 것(`Pointer`). **단추의 켜짐과 커서는 `_show_mode` 하나가 정한다.** 두 값을 바꾸는 곳을 만들면 이것을 부를 것. 새로 만든 패널은 커서가 보통 화살표이므로 `set_layout`의 끝에서도 부른다
- 도구는 모든 탭의 것이다: 도구를 바꾸거나 놓으면 그리던 것을 **모든 탭에서** 버린다. 다른 탭에 남겨 두면 `Pointer`인데 `Enter`로 저장된다. 누르고 있던 끌기도 거기서 끝난다(`stop_drawing`이 `_last_pos`를 비운다): Pan으로 옮기다가 `Esc`를 누르면 남은 움직임이 영상을 넘기면 안 된다
- 감춘 채로 그려지지 않게 하는 것은 그리기 시작할 때다(`_begin_drawing` → `ViewerGrid.show_drawn`). 도구를 고를 때만 보면, 그 뒤에 감췄거나(`T`) 감춰 둔 다른 탭에서 그린 것이 보이지 않은 채 저장된다
- `Esc`는 창의 단축키(`_pointer_action`)다. 패널이 받는 키로만 두면 사이드바를 클릭한 뒤에는 듣지 않는다. 라이브러리 화면에서는 꺼져 있어 검색란이 받는다. 단축키가 먼저이므로 뷰어 화면에 `Esc`를 직접 받는 위젯을 새로 두면 `_use_pointer`에서 함께 다룰 것(`_AreaSelector`가 그렇다). 팝업과 대화상자는 스스로 받는다

### 시리즈를 끌어다 놓기 (v4.11)
- `_SeriesList`가 표시(`_sign`: 프로세스와, 목록을 채울 때마다 바뀌는 번호)와 줄 번호를 넘기고, 패널이 `row_in`으로 확인한다: 다른 탭이나 다른 창의 목록에서 온 번호, 끄는 동안 다시 채워진 목록의 번호는 다른 시리즈이고 다른 환자일 수 있다. 패널이 보이지 않거나 불러오는 중이면 받지 않는다(`_series_in`). 받는 패널은 마우스 아래의 위젯이 아니라 그 자리에 **영상이 보이는** 패널이다(`_seen_at`; 패널은 겹칠 수 있다). 놓으면 그 패널을 활성으로 만들고 더블클릭과 같은 길을 간다
- **패널의 자리로 시리즈를 짐작하지 말 것**: 사용자가 어느 패널에든 무엇이든 넣는다. 라이브러리에서 시리즈를 골라 연 것은 `_focus_series`가 그것이 보이는 패널을 찾아 활성으로 만들고, 없으면 활성 패널에 넣는다
- `load_series`는 확대와 십자선을 지우고 Pan으로 옮긴 자리는 둔다(패널을 맞대어 놓은 배치를 지킨다)

### 측정값 표
- 뷰어의 `Save Measurements...`는 열린 영상의 헤더로, 라이브러리의 `측정값 저장…`은 색인으로 만든다. 둘 다 `LibraryPage._measured_dialog` → `_table_of`. **이름과 ID는 목록의 행이 아니라 잰 파일의 것**(`where['patient']`; 색인에서는 `file.patient`)이다. 누구의 것인지는 `Library.measurements`가 끝까지 정하고, 화면은 이름이나 ID가 `None`이면 비우고 몇 개인지 알린다(`lib_ms_unknown`). 뷰어의 표도 같다: 한 주석을 함께 갖는 파일이 여럿이면(`measured_dialog`에 헤더의 목록이 온다) 모두 똑같이 말하는 것만 쓴다(`all_say`). **모를 때 목록의 이름으로 채우지 말 것**: 목록에는 마지막에 읽은 파일의 이름이 있고, ⚠(`_people`)는 확실할 때만 나온다. UID로 붙은 주석은 그 UID를 가진 파일 가운데 어느 것에 그렸는지 모르므로, **이름과 ID를 따로 보아 모든 파일이 똑같이 말하는 것만** 쓴다: 같은 환자라고 판단해 한쪽의 것으로 채우면 외부 사본에서 지운 이름이 돌아온다. `x-` 주석은 내용이 같은 파일의 것이다. 파일이 색인에 없거나, 디스크의 것이 색인의 것과 다르면(크기와 시각이 다르면 헤더를 보고, 검사, 시리즈, 영상, 환자가 하나라도 다르면) `None`이다. 디스크에 없으면 색인의 것을 쓰고, 끊긴 폴더(`root_online`)의 파일은 묻지도 않는다: 끊긴 네트워크 드라이브는 파일마다 기다리게 하고, 이것은 창의 스레드에서 돈다. 버전 2에서 온 행(`patient`가 NULL)은 헤더를 읽고, 그때도 색인의 그 영상인지 본다. 익명화 컬렉션이면 ID와 대상자 번호 열이 없고, **그 컬렉션에 든 사본에서 잰 줄만** 넣는다. 뷰어와 라이브러리 모두 `LibraryPage._measured_in` → `Library.measured_in` 하나를 거치고, 줄에 적는 것(번호, 날짜, 검사명, 시리즈)은 모두 그 자리에서 읽은 그 파일의 헤더에서 온다. 색인의 `study`와 `series` 행은 폴더가 함께 쓰므로 밖의 파일이 적은 것일 수 있고, 뷰어에 열린 것은 사본의 자리에 있던 다른 파일일 수 있다. 그래서 파일이 색인의 행과 똑같고(크기, 시각, `_index_rows`가 지금 만드는 것), 뷰어에서는 열린 헤더도 지금 파일과 같은 말을 할 때만 넣는다: 하나라도 느슨하게 하면 앞 파일에서 잰 값에 새 파일의 번호가 붙는다. UID가 같은 파일이 다른 곳에도 있으면 끝까지 같을 때만(`filecmp`) 넣고, 볼 수 없으면 뺀다. `content_id`는 2 MB(`SEEN_WHOLE`)보다 큰 파일의 가운데를 보지 않으므로 같은 파일이라는 근거가 아니다. 뷰어의 탭이 익명화 컬렉션에서 열렸는지는 탭의 `@<root_id>`로 정한다(`_copies`): 목록에서 검사가 잠깐 숨었거나 컬렉션을 뺐다고 보통 표로 바꾸면 이 확인을 모두 건너뛴다. 뺀 수는 `lib_ms_elsewhere`로 알린다. 익명화 컬렉션에서 나가는 표를 새로 만들면 여기처럼 파일에서 읽을 것. 이름이 든 표를 익명화 컬렉션 폴더 안에 저장하지 못하는 것은 검사 목록과 같다 (`_ask_table`)

## 사용자 데이터 경로 (`_app_data_dir`, line 173)
- `%APPDATA%\HwangViewer\settings.json` — 언어 설정 (옛 위치 `dicom_viewer.py` 옆 `settings.json`은 읽기만 함)
  - one-file EXE에서 `__file__` 옆은 종료 시 삭제되는 임시 폴더라 설정이 저장되지 않았음
- `viewer.log` — `[TIMER]` 로그 (`_log()`, 1 MB 넘으면 `viewer.log.1`로 교체). 창 모드 EXE는 콘솔이 없으므로 여기서 확인
- `crash_log.txt` — 처리 안 된 예외 + faulthandler (`_install_crash_logging`, line 274)
  - Windows에서 화면을 읽는 프로그램(보안, 원격, 화면 낭독)이 붙으면 faulthandler가 오류가 아닌 `0x8001010d`를 스레드마다의 스택과 함께 적는다. 다음에 켤 때 `_tidy_crash_log`가 한 줄로 줄인다. 다른 오류는 하나도 건드리지 않는다: faulthandler가 쓰는 모양의 줄만 지우고, 모르는 줄이 나오면 거기서 멈춘다. 다른 창이 파일을 열고 있거나 그 사이에 파일이 늘었으면 그대로 둔다
  - 커스텀 `sys.excepthook` 때문에 슬롯 안 예외로 PyQt6가 앱을 abort하지 않음 → 상태바에 안내
- `%LOCALAPPDATA%\HwangViewer\library.db` (+ `-wal`, `-shm`) — 스터디 색인 (`_local_data_dir`, line 184). **환자 이름·ID가 들어 있음**
  - `%APPDATA%`가 아닌 이유: 도메인 PC에서는 네트워크 공유로 리디렉션되는 경우가 많고, 네트워크 위의 SQLite는 손상 위험이 있음
- `%LOCALAPPDATA%\HwangViewer\thumbs\` — 라이브러리 시리즈 썸네일 PNG 캐시 (6000개 넘으면 오래된 것부터 정리). 이름은 스터디와 시리즈 UID, 그림을 만든 파일의 경로의 해시. v4.10까지는 경로 없이, v4.9.0까지는 시리즈 UID만으로 지어 다른 환자의 것일 수 있으므로 보여 주지 않고, 새로 만들 때 지운다
- `<프로그램 폴더>\HwangViewer-library.db` — 있으면 `library.db` 대신 이 파일을 색인으로 쓴다 (`_open_library`, `_program_dir`; 열지 못하면 사용자별 색인으로). 썸네일 캐시는 항상 `%LOCALAPPDATA%`. `.gitignore`에 있음 (환자 이름·ID)

## 아키텍처 핵심 사항
- PyQt6 기반 — QPixmap/QImage는 반드시 main thread에서 생성
- 썸네일 병렬화 시: numpy array까지만 thread에서 처리, QPixmap 변환은 main thread
- `multiprocessing.freeze_support()` — 파일 상단(PyQt6 import 전)에서 호출: EXE 워커가 Qt DLL을 로드하지 않음. `main()` 아래에도 남아 있음
- 워커에서 도는 함수(`_read_dicom_header(s)`, `_read_pixel_array`, `_thumbnail`, `read_index_record(s)`, `read_with_stat`, `read_identifiers`, `anonymize_files`, `erased_picture`, `frames_of_file`, `hve.copy_files`, `hv_nifti.convert_series`)는 top-level·Qt 없이 유지 (pickle + 워커에 Qt 없음). `hv_dicom.py`/`hv_library.py`/`hv_anonymize.py`/`hv_export.py`/`hv_nifti.py`에 두고 이 모듈들은 Qt를 import하지 않는다
- 명령줄 인자로 경로를 받으면 시작 시 로드 (탐색기에서 exe에 폴더 드롭, 보내기 메뉴)
- 헤더 캐시 `_header_cache`: 같은 폴더(또는 같은 스터디) 재로드 시 1단계 스킵
- 버전 문자열은 `APP_VERSION` 하나 (창 제목, 로딩 창, About, spec의 파일 버전 정보)

## 주요 클래스 위치

`dicom_viewer.py`

| 클래스 | Line | 역할 |
|--------|------|------|
| `LocaleManager` | 862 | i18n 싱글톤 (한국어, 영어, 스페인어, 일본어, 중국어) |
| `GroupSyncManager` | 1078 | 멀티패널 슬라이스 동기화 관리 (탭마다 하나) |
| `AutoSizeLabel` | 1259 | 동적 폰트 크기 자동 조정 라벨 |
| `_ClipPlayer` | 1306 | 클립 재생 (패널마다 하나) |
| `_ClipBar` | 1394 | 클립 아래의 재생 단추와 위치 막대 |
| `_Marks` | 1528 | 열린 영상의 주석과 대표 표시, 저장, 되돌리기 (창에 하나) |
| `DicomPanel` | 1751 | 단일 슬라이스 뷰어 (W/L, 줌, 팬, 어노테이션) |
| `BValueOverlay` | 3747 | DWI b-value 필터 오버레이 |
| `SyncBadge` | 3841 | 패널별 그룹 동기화 뱃지 (클릭으로 토글) |
| `ViewerGrid` | 3891 | 멀티패널 레이아웃 그리드 (탭마다 하나) |
| `_AreaSelector` | 4476 | ROI 영역 선택 위젯 (Ctrl+Alt+C) |
| `_LayoutPicker` | 4593 | 레이아웃 선택 다이얼로그 |
| `SeriesSidebar` | 4751 | 왼쪽 사이드바 (시리즈 목록 + 썸네일, 탭마다 하나) |
| `LoadingWindow` | 4955 | 4단계 진행 상황 표시 스플래시 화면 |
| `_StudyTabBar` | 5068 | 페이지 위 탭 줄 (라이브러리 + 열린 스터디), 가운데 클릭으로 닫기 |
| `_KeyMenu` | 5136 | 항목마다 글자 키 하나로도 고를 수 있는 팝업 메뉴 (`C` 닫기 선택) |
| `_ViewerSession` | 5163 | 뷰어 탭 하나: 자기 `SeriesSidebar` + `ViewerGrid` + `GroupSyncManager` + 시리즈 목록 |
| `DicomViewer` | 5233 | 메인 윈도우 (QMainWindow). 중앙은 탭 줄 + `QStackedWidget`(라이브러리 / 탭별 뷰어 페이지) |

`hv_library.py` / `hv_library_ui.py`

| 클래스 | 위치 | 역할 |
|--------|------|------|
| `Library` | hv_library.py:1302 | SQLite 색인: 폴더 등록, 스캔, 스터디·시리즈 조회, 상태/메모/태그 |
| `_SyntheticIds` | hv_library.py:648 | UID 없는 파일의 스터디·시리즈 ID (폴더 내용 기반) |
| `LibraryScanner` | hv_library_ui.py:2221 | 백그라운드 스캔 스레드 (등록 폴더를 차례로 색인, Qt 시그널로 진행 보고) |
| `CollectionCopier` | hv_library_ui.py:2315 | 컬렉션으로 복사하고 검사를 내보내는 백그라운드 스레드 (작업을 차례로, 진행·중지) |
| `_FormDialog` | hv_library_ui.py:3211 | 폴더를 만드는 창의 공통 부분 (저장 위치, 고르는 단추, 글에 맞춘 높이. 아래로 자라다 화면을 벗어나면 위로 옮긴다) |
| `_ExportDialog` | hv_library_ui.py:3412 | 검사 내보내기 (형식, 시리즈 이름, 저장 위치·폴더 이름, 안 되는 이유) |
| `_SourceTree` | hv_library_ui.py:2850 | 왼쪽 트리: 스터디를 컬렉션 위에 드롭 |
| `_NewCollectionDialog` | hv_library_ui.py:3308 | 새 컬렉션 (이름, 저장 위치, 익명화 여부·번호 앞글자·날짜 처리, 클라우드 동기화 경고) |
| `_FieldsForm` | hv_library_ui.py:2970 | 연구·교육 컬렉션의 입력 칸 (오른쪽, 상세 아래) |
| `_ReadingDialog` | hv_library_ui.py:3570 | 파일을 다시 읽는 동안의 진행과 취소 (`_certain`) |
| `_LeftOutDialog` | hv_library_ui.py:3521 | 익명화 사본이나 내보내기에서 빠진 영상, 옮기지 않은 입력 칸의 목록 |
| `_StudyModel` / `_StudyProxy` | hv_library_ui.py:2662 / 2800 | 스터디 표 모델, 검색·기간·모달리티·보기 필터와 정렬 |
| `ReviewDialog` / `Item` / `_Canvas` | hv_review_ui.py:196 / 55 / 93 | 초음파 확인 창 / 확인하는 영상 하나 / 끌어서 지우는 그림 |
| `LibraryPage` | hv_library_ui.py:3608 | 라이브러리 화면 (소스 트리, 검색, 스터디 표, 시리즈 썸네일, 상세) |

## 주요 함수 위치

| 함수 | 위치 | 역할 |
|------|------|------|
| `_read_dicom_header()` / `_read_dicom_headers()` | hv_dicom.py:114 / 129 | 워커용 헤더 읽기 (단건 / 배치) |
| `_read_pixel_array()` | hv_dicom.py:458 | 영상이나 프레임 하나의 화소: float32 회색 또는 uint8 RGB (패널, prefetch, 썸네일 공용) |
| `_thumbnail()` | hv_dicom.py:520 | 썸네일용 bytes, 회색 또는 RGB (워커) |
| `images_of()` / `_frames_of()` / `image_starts()` / `image_key()` | hv_dicom.py:305 / 314 / 336 / 341 | 파일 하나를 넘겨 볼 항목들로 / 프레임별 헤더 / 영상이 시작하는 자리 / 영상 하나를 가리키는 키 |
| `_read_frame()` / `windowed()` | hv_dicom.py:413 / 509 | 프레임 하나만 읽기 / W/L을 적용한 화면 값 |
| `scale_between()` | hv_dicom.py:549 | 두 점 사이에서 통하는 mm/화소, 모르면 (None, None) |
| `_collect_dicom_candidates()` | hv_dicom.py:641 | 후보 파일 수집 |
| `_tag()` / `_fmt_date()` | hv_dicom.py:710 / 734 | 태그 값 → 표시용 문자열 (한글 인코딩 처리) |
| `_get_pool()` / `_ensure_pool_warm()` / `_trim_idle_pool()` | 88~ | 워커 풀 생성 / 미리 띄우기 / 유휴 종료 |
| `_discard_pool_if()` | 140 | 라이브러리 스캐너가 쓰던 풀이 깨졌을 때만 버림 |
| `_app_data_dir()` / `_local_data_dir()` | 173 / 184 | 설정·로그 폴더 / 색인·썸네일 폴더 |
| `_log()` / `_install_crash_logging()` | 228 / 274 | 로그, 크래시 로그 |
| `DicomPanel._begin_drawing()` / `_annotation_move()` / `_annotation_release()` | 2763 / 2811 / 2845 | 주석을 그리고 옮기기: 누르기 / 끌기 / 놓기 |
| `DicomPanel._new_mark()` / `_measured()` / `_with_copies()` | 2509 / 2503 / 2518 | 주석 만들기 / 값 재기 / 다른 b-value와 동기화 그룹에 같은 ROI |
| `DicomPanel.load_series()` | 1841 | 패널에 시리즈 로드, 픽셀 캐시·W/L 초기화 |
| `DicomPanel._get_pixel()` | 1963 | 캐시 → prefetch 결과 → 디스크 순으로 픽셀 확보 |
| `DicomPanel._schedule_prefetch()` | 2072 | 주변 슬라이스 미리읽기 |
| `DicomPanel._read_ahead()` | 2054 | 미리읽기 하나를 스레드나 워커에 맡기기 |
| `DicomPanel._render()` | 2134 | 현재 슬라이스 QPixmap 렌더 |
| `ViewerGrid.load_multi_series()` | 4209 | 여러 패널에 시리즈 분배 |
| `DicomViewer._scan_headers()` | 5811 | 1단계 헤더 스캔 |
| `DicomViewer._make_thumbnails()` | 5847 | 3단계 144×144 썸네일 (병렬) |
| `DicomViewer._load_path()` / `_load_candidates()` / `_load_into_tab()` | 6346 / 6366 / 6386 | 경로 열기(0단계) / 재진입 방지 / 1~4단계 + 탭 선택 |
| `DicomViewer.toggle_library()` / `_show_library()` | 6531 / 6535 | 라이브러리 ↔ 현재 뷰어 탭 전환 (`W`) |
| `DicomViewer._new_session()` / `_tab_for_load()` / `_activate_session()` / `_close_session()` | 6565 / 6660 / 6694 / 6778 | 탭 만들기 / 로드가 들어갈 탭 고르기 / 현재 탭 바꾸기 / 탭 닫기 |
| `DicomViewer._ask_close_tabs()` | 6755 | `C`: 이 환자만 / 모든 환자 닫기 선택 팝업 |
| `DicomViewer._name_session()` / `_make_room_for_tab()` | 6626 / 6675 | 탭 제목·툴팁 / 탭 수 상한에서 오래된 탭 닫기 제안 |
| `DicomViewer._open_from_library()` / `start_library()` | 6864 / 6899 | 라이브러리에서 스터디 열기 / 시작 시 화면 선택 + 백그라운드 재스캔 |
| `DicomViewer._toggle_key_image()` / `_show_key_images()` / `_save_measurements()` | 7205 / 7213 / 7240 | `K` / `Shift+K` / 이 탭의 측정값 표 |
| `DicomViewer._open_dropped()` | 7438 | 드롭: 폴더 여러 개면 탭 하나씩, 아니면 첫 항목 |
| `read_index_record()` | hv_library.py:342 | 워커용 색인 레코드 읽기 (필요한 태그만) |
| `tell_apart()` / `_sort_out()` / `says_most()` | hv_library.py:1204 / 1177 / 1255 | 함께 연 파일이 누구의 것인지 / 같은 사람끼리 묶고 두 사람 중 누구인지 모르는 것 가려내기 / 누구인지 가장 잘 적힌 헤더 |
| `_common_dir()` | hv_library.py:940 | 정렬상 첫·끝 경로로 스터디의 공통 폴더 계산 |
| `Library.add_root()` / `scan_root()` | hv_library.py:1490 / 1598 | 폴더 등록 (겹침 처리) / 증분 스캔 |
| `Library.studies()` / `study_files()` | hv_library.py:1902 / 1999 | 목록용 스터디 행 / 열 파일 목록 (같은 영상의 사본 제거) |
| `Library.unread()` / `read_again()` / `LibraryPage._certain()` | hv_library.py:1786 / 1814 / hv_library_ui.py:5271 | 누구의 것인지 다시 읽어야 하는 파일 / 지금 읽기 / 쓰기 전의 확인 |
| `Library.create_collection()` / `adopt_collection()` | hv_library.py:2463 / 2512 | 새 컬렉션 / 디스크에 있는 컬렉션 등록 |
| `Library.copy_plan()` / `register_copy()` | hv_library.py:2852 / 3603 | 복사할 파일과 자리 정하기 / 복사 전에 `collection.json`에 등록 |
| `Library.make_sub()` / `rename_sub()` / `drop_sub()` / `move_copies()` / `make_folder()` | hv_library.py:2572 / 2610 / 2626 / 2797 / 2559 | 하위 컬렉션 만들기 / 이름 / 지우기 / 스터디 옮기기 / 등록 폴더에 빈 폴더 |
| `LibraryPage.make_folder()` / `move_studies()` / `delete_sub()` | hv_library_ui.py:6235 / 6201 / 6300 | 하위 폴더·컬렉션 만들기 / 옮기기 / 지우기 |
| `Library.sync_collection()` | hv_library.py:3657 | `collection.json` ↔ 색인 맞추기 (3-way) |
| `Library.set_fields()` / `set_purpose()` / `unwritten_fields()` | hv_library.py:2066 / 2094 / 2085 | 입력 칸 저장 / 용도 바꾸기 / `collection.json`에 아직 못 쓴 검사 수 |
| `Library.put_marks()` / `marks_on()` / `marks_of()` / `measurements()` / `measured_in()` | hv_library.py:2122 / 2149 / 2159 / 2185 / 2247 | 주석 저장 / 영상들의 것 / 스터디의 것 / 측정한 것과 그 자리 / 익명화 컬렉션의 사본에서 잰 것만 |
| `Library._sync_marks()` / `_carry_marks()` / `_is_on()` / `_identities()` | hv_library.py:2303 / 3452 / 3510 / 3371 | 컬렉션의 주석 파일과 맞추기 / 익명화 사본으로 옮기기 / 사본의 영상에 그린 것이 확실한지 / 그 검사에 적힌 이름과 번호 |
| `inside()` / `region()` / `length()` / `lines()` / `cells()` | hv_marks.py:279 / 301 / 260 / 316 / 340 | ROI에 드는 화소 / 면적과 통계 / 거리 / 화면의 글 / 표의 칸 |
| `Library.trash_list()` / `forget_copy()` | hv_library.py:3802 / 3872 | 빼기: 휴지통으로 보낼 것 / 색인·`collection.json`에서 지우기 |
| `Library.create_anonymous()` / `start_anonymous()` / `undo_anonymous()` | hv_library.py:2490 / 3185 / 3294 | 익명화 컬렉션 만들기 / 스터디에 번호·날짜 이동·폴더 배정 / 끝까지 봤는데 넣을 것이 없을 때 되돌리기 |
| `Library.copy_into()` / `linking_table()` | hv_library.py:2958 / 3587 | 복사 실행 (컬렉션 종류에 맞게) / 연결표 행 |
| `Library.export_plan()` / `export_studies()` | hv_library.py:3040 / 3071 | 내보낼 파일 목록 / 내보내기 실행 (중지 파일, 워커 풀 유지) |
| `Library.filters()` / `save_filter()` / `_filters_moved()` | hv_library.py:2397 / 2419 / 2448 | 저장된 필터 읽기 / 저장 / 폴더가 옮겨졌을 때 경로 고치기 |
| `export()` / `copy_files()` / `write_directory()` | hv_export.py:95 / 294 / 389 | 내보내기 전체 / DICOM 워커 작업 하나 / DICOMDIR 쓰기 |
| `convert_series()` / `_arrange()` / `_step()` / `_volumes()` | hv_nifti.py:598 / 359 / 307 / 336 | NIfTI 워커 작업 하나 / 영상을 볼륨으로 나누기 / 간격 확인 / 같은 자리의 여러 영상 나누기 |
| `anonymize_files()` / `anonymize_studies()` | hv_anonymize.py:1183 / 1202 | 워커 작업 하나 / 복사 작업 전체 |
| `image_regions()` / `erased_frame()` / `_erase()` / `_is_black()` | hv_anonymize.py:348 / 427 / 506 / 551 | 초음파 영상의 영역 / 지운 화소(화면과 사본 공용) / 데이터셋의 화소 바꾸기 / 쓴 파일 확인 |
| `LibraryPage._review()` / `_add_reviewed()` | hv_library_ui.py:5675 / 5697 | 확인 창 띄우기 / 확인한 영상 복사 |
| `Library._carry_fields()` / `text_identifiers()` / `found_in_text()` | hv_library.py:3316 / hv_anonymize.py:735 / 805 | 적어 둔 내용을 익명화 사본으로 옮기기 / 글에서 찾을 이름·번호·날짜 / 글 검사 |
| `why_not()` / `anonymize()` / `_passes()` | hv_anonymize.py:368 / 996 / 1052 | 빼야 할 영상인지 / 데이터셋 익명화 / 쓴 파일 다시 검사 |
| `LibraryPage.save_linking_table()` / `save_list()` / `_save_table()` | hv_library_ui.py:5988 / 6012 / 5958 | 연결표 / 검사 목록 저장 (`.xlsx` 또는 CSV) / 둘이 같이 쓰는 파일 쓰기 |
| `LibraryPage.measurements_dialog()` / `measured_dialog()` / `_table_of()` | hv_library_ui.py:6058 / 6082 / 6125 | 측정값 저장: 고른 스터디 / 뷰어의 탭 / 표의 행 |
| `LibraryPage.hide_diagnoses()` / `_cover()` / `hides_diagnosis()` | hv_library_ui.py:4484 / 4501 / 4472 | 진단 가리기 켜고 끄기 / 고른 검사의 칸 가리기 / 뷰어가 묻는 것 |
| `ViewerGrid.hide_diagnosis()` | 4294 | 그 탭의 오버레이에서 검사명 빼기 |
| `LibraryPage.add_to_collection()` / `take_out()` / `delete_collection()` | hv_library_ui.py:5585 / 6177 / 6420 | 컬렉션에 복사 / 빼기 / 삭제 |
| `LibraryPage.export_studies_dialog()` / `_on_exported()` | hv_library_ui.py:5817 / 5874 | 내보내기 창 / 결과 알리기 |
| `LibraryPage._set_conditions()` / `_on_conditions()` / `save_filter()` / `_count()` | hv_library_ui.py:4744 / 4769 / 4824 / 4780 | 검색란과 단추 채우기 / 사용자가 조건을 바꿨을 때 / 필터 저장 / 필터가 찾는 검사 수 |
| `merge_fields()` | hv_collection.py:562 | 입력 칸의 3-way 병합 |
| `LibraryPage._arrange()` / `_show_fields()` / `_save_fields()` | hv_library_ui.py:4405 / 5037 / 5058 | 보는 컬렉션에 맞게 열·오른쪽 칸 배치 / 입력 칸 채우기 / 저장 |
| `DicomViewer._close_sources()` | 6819 | 휴지통으로 갈 사본을 열어 둔 탭 닫기 |
| `_dir_tree()` / `LibraryPage._attach_dirs()` | hv_library_ui.py:2043 / 4294 | 하위 폴더 트리 만들기 / 펼칠 때만 항목 생성 |
| `LibraryPage.reload()` / `open_selected()` / `add_folders()` | hv_library_ui.py:4139 / 5184 / 6454 | 목록 새로고침 / 선택 스터디 열기(여러 개면 탭 하나씩) / 폴더 등록 + 스캔 |

## 확장 지점 (`hv_extend.py`, v4.9.3)

연구 모듈이 코어에 닿는 길은 이것뿐이다. 코어는 모듈의 이름을 모르고, 지금은 아무것도 불러오지 않는다.

- 모듈에는 `attach(host)`가 있고 `DicomViewer.extend('이름')`이 부른다. 모르는 코드를 부르는 곳은 `Host.attach`의 `import_module` 하나다(`test_editions`가 센다). 모듈은 `hv_*`를 import해도 되지만 `dicom_viewer`는 안 된다. 쓰는 예는 `tests/fake_extension.py`
- **등록한 것은 모두 되돌릴 수 있어야 한다.** `Host._undo`에 되돌리는 일을 넣는다. `attach`가 도중에 실패하거나 `drop_extension`, 프로그램 종료(`aboutToQuit`) 때 거꾸로 돌린다. 새 확장 지점을 만들면 여기에 넣고 `test_all_of_it_comes_and_goes`의 `look`이 보는 것에 더할 것
- **모듈의 실수가 뷰어를 멈추면 안 된다.** 모듈의 함수를 부르는 곳은 모두 예외를 받아 `Host.failed`로 보낸다: 로그에는 종류와 자리만(`place_of`; 오류의 글에는 환자 이름이 있을 수 있다), 상태바에는 모듈의 이름만. 그림 층은 실수하면 바로 뺀다(움직일 때마다 되풀이되므로)
- 그림 층은 영상 바로 위, 글과 주석 아래에 그리고 주석과 같이 `T`로 감춰진다. 마우스는 도구를 고르지 않았고 주석이 없는 자리의 보통 왼쪽 누르기만 받는다. 누른 동안 영상이 바뀌면 `cancel`, 창이 떠서 놓기를 못 받았으면 다음 움직임에서 `cancel`이다
- `opened`/`closed`/`shown`은 `_tell_studies` 하나가 전의 것과 비교해 알린다. **로딩 중에는 알리지 않는다**(탭이 반만 찼다). `Study`는 로드마다 새것이고, 늦게 온 결과는 `is_open`을 보고 버린다
- 모듈의 동작은 `QActionGroup`으로 라이브러리 화면에서 꺼지고 `_viewer_actions`에 들어가지 않는다: 모듈이 스스로 꺼 둔 것이 돌아올 때 켜지면 안 된다. 이미 쓰는 단축키는 `ValueError`다(Qt는 둘 다 듣지 않는다). 패널이 직접 받는 키를 늘리면 `_KEYS`에도 넣을 것
- 주석은 `_measure` 하나로 잰다: 손으로 그린 것과 모듈이 만든 것(`_Marks.draw`)의 값이 같다
- 라이브러리의 메뉴 항목은 `_certain`과 `_still_here`를 거친 검사만 받는다. 내보내기 단계는 다 쓴 뒤에 복사 스레드에서 돌고, 실패하면 결과 창에 이름이 나온다(`unfinished`)
- 모듈의 설정은 `settings.json`의 `modules` 아래에 모듈마다 따로 둔다

### 판 (`HWANG_EDITION`)
- `clinical`(기본)과 `research`. 다른 말이면 빌드가 멈춘다: 모르는 새 다른 판이 나오면 안 된다. 연구판은 `research/`의 모듈을 모두 숨은 import로 넣고(이름으로 불러오므로 분석에 보이지 않는다) EXE 이름이 `HwangViewer-Research`다. 임상판은 `research`, `anthropic`, `openai`, `httpx`를 excludes에 넣어 빌드 PC에 깔려 있어도 들어가지 않게 한다. torch 같은 모델 패키지는 두 판 모두 뺀다

## 뷰어 탭 (여러 스터디 동시에 열기)

중앙 위젯 = 탭 줄(`_StudyTabBar`) + `QStackedWidget`. 탭은 `📚 라이브러리` 하나와 열린 스터디마다 하나.

- 탭 하나 = `_ViewerSession` 하나 = 자기 사이드바·그리드·동기화 관리자. 상태를 저장/복원하지 않고 **위젯을 그대로 둔 채 페이지만 바꾼다** → 레이아웃, W/L, 줌, 팬, b-value 필터, 동기화 그룹이 탭마다 그대로 남는다 (주석은 탭이 아니라 영상에 붙는다)
- `DicomViewer.viewer_grid` / `sidebar` / `sync_manager` / `_series_list` / `_series_page`는 **현재 탭(`self._session`)으로 가는 property**다. 기존 코드는 이름 그대로 쓰면 현재 탭에 작용한다. 다른 탭을 건드리려면 `session.grid` 등을 직접 쓴다
- 스터디가 없을 때는 닫을 수 없는 빈 탭("뷰어") 하나가 있다(`source is None`). 첫 로드는 새 탭을 만들지 않고 이 탭을 채운다. 마지막 탭을 닫으면 빈 탭이 다시 생기고, 등록된 폴더가 있으면 라이브러리로 돌아간다
- 같은 것을 다시 열면(`source`와 `_ViewerSession.files` 일치) 새로 읽지 않고 그 탭으로 이동. 파일이 늘거나 줄거나 옮겨졌거나 내용이 바뀌었으면(크기, 수정 시각) 같은 탭에 다시 로드. 이때 **앞의 헤더를 가진 것이 탭에 남으면 안 된다**: `Space`가 되돌릴 배치(`ViewerGrid._saved_multi`)도 비운다. 헤더나 시리즈를 따로 들고 있는 것을 만들면 `_load_into_tab`에서 같이 비울 것
- 뒤로 간 탭은 `release_pixels()`로 픽셀 캐시를 비운다 (화면에 떠 있던 QPixmap은 유지). 헤더와 썸네일은 탭이 열려 있는 동안 메모리에 남으므로 `_MAX_STUDY_TABS = 10` 상한. 상한에서는 가장 오래 안 본 탭을 닫을지 묻는다
- 로딩 중(`self._loading`)에는 다른 로드, 다른 뷰어 탭으로 전환, 탭 닫기를 막는다. 로딩이 `processEvents()`를 돌리기 때문에, 그 사이 `self._session`이 바뀌면 영상이 다른 환자 탭에 들어간다. **로딩 경로에 새 코드를 넣을 때 `self._session`이 중간에 바뀌지 않는다는 이 전제를 깨지 말 것**
- 새 탭은 직전 탭의 오버레이 표시(T)와 Cross-reference 상태를 이어받는다. 레이아웃은 사용자가 직접 고른 경우(`layout_chosen`, `_change_layout`에서 설정)에만 이어받고, 아니면 시리즈 수로 자동 선택
- 툴바는 단추의 폭을 재 두고(`_tb_widths`) 줄을 나눈다. 글이 바뀌는 단추가 있으면 폭도 다시 알려야 한다: 재 둔 것보다 넓어지면 그 줄의 마지막 단추가 숨는다. `Series 1-4 / 4 (p1/1)`은 `_fit_page_label`이 하고, 폭은 이 검사의 어느 쪽에서도 들어가는 것(`_page_width`)이라 ▶가 움직이지 않는다
- 탭의 글은 `_StudyTabBar.fit`이 정한다: 모두 들어가는 가장 긴 제목(이름·종류·날짜 → 이름·종류 → 이름). 짧은 제목이 같은 탭은 날짜까지 둔다. Qt의 줄임(`ElideRight`)은 탭을 최소 폭으로 만들며 앞쪽도 자르므로 쓰지 않는다. 제목을 바꾸면 `fit()`을 부를 것
- 탭 줄은 `NoFocus` — 방향키는 항상 활성 패널의 슬라이스 이동
- **탭 줄은 휠을 받지 않는다** (`_StudyTabBar.wheelEvent`). Qt는 휠을 위로 굴리면 왼쪽 탭으로 가는데 맨 왼쪽이 라이브러리이고, 탭 줄은 맨 위 패널에 붙어 있다: v4.10까지는 휠로 넘기다가 마우스가 거기 닿으면 저절로 라이브러리가 나왔다. macOS의 스타일은 그러지 않으므로 이런 것은 `Fusion`으로 볼 것(시험은 offscreen이면 Fusion이다). 라이브러리로 갈 때마다 누가 불렀는지를 `[VIEW] to the library (함수 이름)`으로 `viewer.log`에 적는다
- 단축키: `Ctrl+W` 탭 닫기, `Ctrl+Tab`/`Ctrl+PgDn` 다음, `Ctrl+Shift+Tab`/`Ctrl+PgUp` 이전. 탭 가운데 클릭 = 닫기, 우클릭 메뉴 = 닫기/다른 탭 닫기/모두 닫기
- `C` (`_ask_close_tabs`): 현재 탭 아래에 `_KeyMenu` 팝업 — 다시 `C`/`Enter` = 이 환자만 닫기, `A` = 모든 환자 닫기(`_close_all_sessions`), `Esc` = 취소. `X` 옆 글쇠라 잘못 누르기 쉬우므로 탭이 하나여도 묻는다. 뷰어 전용 액션이라 라이브러리 화면에서는 꺼져 있고 글자는 검색으로 간다. `_KeyMenu`는 글자 키를 직접 처리한다(Qt 메뉴 니모닉은 macOS에서 꺼져 있음). 팝업은 `popup()`으로 띄우므로 테스트는 `QApplication.activePopupWidget()`에 키를 보낸다
- 메시지 상자의 확인/예/아니요/취소는 `_ButtonTexts`(QTranslator)가 `btn_*` 문자열로 바꾼다. 새 대화상자는 표준 버튼을 그대로 쓰면 된다
- 탭 문자열(`tab_*`, `status_tab_switched`, `status_loading_busy`)은 `dicom_viewer.py`의 `_TRANSLATIONS`에 5개 언어로 있음

## 스터디 라이브러리 (worklist)

`W` 키, 툴바 `📚 Library`, 또는 탭 줄의 `📚 라이브러리` 탭으로 같은 창 안에서 라이브러리 ↔ 뷰어를 오간다. 등록된 폴더가 있고 명령줄 경로가 없으면 라이브러리 화면으로 시작한다.

### 원칙
- **폴더** = 사용자의 DICOM 폴더를 제자리에서 색인만 한다. 절대 수정·이동·삭제하지 않는다. "목록에서 제거"도 색인만 지운다. 쓰는 것은 사용자가 시킨 빈 하위 폴더 하나뿐이다(`make_folder`)
- **컬렉션** = 항상 복사본. "복사할까 링크할까"를 묻지 않는다. 지우는 것은 컬렉션 안의 복사본뿐이고, 언제나 휴지통으로 보낸다 (휴지통이 없는 위치면 지우지 않고 알린다)
- 색인은 다시 만들 수 있는 캐시다. 손상되면 `library.db.damaged-<시각>`으로 옮기고 새로 만든다. 스키마 버전이 바뀌면 색인 테이블만 비우고 재스캔
- 사용자가 입력한 것(`study_user`: 상태, ★, 메모, 태그, 연 시각)은 StudyInstanceUID에 묶여 재스캔·색인 재생성·폴더 재등록 후에도 남는다
- 연결이 끊긴 드라이브의 스터디는 목록에 회색으로 남고 열기만 막힌다 (지우지 않음)
- 로그(`[LIBRARY] scan folder #<id>: …`)에는 개수와 시간만 쓴다. 환자 이름·ID·경로를 로그에 쓰지 않는다

### 색인 (`hv_library.py`)
- 테이블: `root`(등록 폴더), `file`(root_id + 상대경로, size, mtime_ns, SOP UID, `series_id` — NULL이면 "DICOM 아님"으로 기억, `patient` — 그 파일의 [ID, 이름, 생년월일]; NULL이면 버전 2에서 와서 아직 읽지 않은 것. DICOM이 아닌 파일은 `''`이고, NULL이면 v4.9.2까지가 적은 것), `series`(id; 스터디와 시리즈 UID로 하나), `study`, `study_root`(스터디가 어느 폴더에 몇 장, 그 안의 어느 하위 폴더 `subdir`, 거기 있는 서로 다른 `file.patient` `patients`), `study_user`, `study_fields`(연구·교육 컬렉션의 입력 칸), `mark`(주석과 대표 표시), `anon_set`/`anon_study`/`anon_mark`(익명화 사본), `meta`
- `SCHEMA_VERSION = 3` (2에서 `study_root.subdir` 추가, 3에서 `series.id`, `file.series_id`, `file.patient`, `study_root.patients`). 1과 2는 `_upgrade`가 한 트랜잭션으로 바꾸고(버전 번호까지; 50만 장에서 Mac 1.1초, 노트북 2.9초), 안 되면 되돌린 뒤 색인 테이블을 비우고 재스캔한다. 그 밖의 버전도 비우고 재스캔이다. v4.9.0이 버전 3을 열어도 그렇게 되고, 사용자가 입력한 것은 남는다
- **UID는 겹칠 수 있다.** 여러 환자의 파일에 같은 UID를 넣는 익명화 프로그램이 있다
  - 시리즈: UID 하나로 찾지 말고 언제나 스터디와 함께 찾을 것. 버전 2까지는 시리즈 UID가 키여서, 두 환자의 파일이 나중에 읽은 환자의 것이 되었다. 그래서 `_upgrade`는 섞였을 수 있는 파일(`_shared_series`: 두 폴더 이상에 있는 시리즈, 한 폴더 안에서 영상 번호가 겹치거나 없는 시리즈)의 `mtime_ns`를 NULL로 두어 다음 스캔이 다시 읽게 한다. 나머지 시리즈는 한 파일만 -1로 두어 읽게 한다(환자를 알려고). 같은 폴더에서 번호까지 겹치지 않으면 알아보지 못한다
    - **`mtime_ns`가 NULL인 파일은 누구의 것인지 모른다. 다시 읽기 전에 쓰지 말 것.** 검사의 파일을 쓰는 일(열기, 복사, 내보내기, 측정값, 빼기, 삭제, 폴더 전체의 메뉴)은 먼저 `LibraryPage._certain`을 거친다: `Library.unread`가 그 검사와 UID가 같은 시리즈의 파일을 모두 찾고, 2,000개(`_READ_NOW`)까지는 그 자리에서 `read_again`으로 읽고, 넘으면 스캔을 걸고 기다리라고 알린다. 새로 파일을 쓰는 기능을 만들면 여기를 거치게 할 것. -1은 막지 않는다.
      - 열기만 `whole=False`이다. 나머지는 그 검사가 있는 폴더의 그런 파일을 **모두** 읽는다: 검사에 시리즈가 모자란 것은 그 검사만 보아서는 알 수 없다(다른 환자의 검사에 적혀 있다)
      - 읽으면 검사가 나뉘거나 그 자리에서 없어진다. 목록의 행은 그 뒤에 다시 가져오고, 고른 검사는 `_still_here`로 거른다
      - 읽기는 `lib-read-again` 스레드이고, 0.4초(`_READ_QUIETLY`)가 넘으면 `_ReadingDialog`가 뜬다. 그 창의 고리가 도는 동안 타이머와 시그널이 온다. 취소하면 읽던 묶음까지만 읽고, 다음 읽기는 그것이 끝나기를 기다린다(휴지통으로 갈 폴더에 열린 파일이 없게). **취소한 읽기는 늦게 끝날 수 있다**: `_writing` 안에서(아래) 아직 NULL인 파일의 것만 쓴다. 폴더를 바꾸는 일은 먼저 `_stop_reading`으로 스캔과 이것을 멈춘다. 끌어다 놓기는 놓은 것이 끝난 뒤에 처리한다(`QueuedConnection`)
      - 그런 시리즈는 썸네일도 보이지 않는다(`series_of`의 `certain`)
  - 영상: SOP UID가 같아도 (시리즈, 영상 번호)까지 같아야 사본이다 (`study_files`, `copy_plan`, `export_plan`). 다르면 다른 영상이고, UID가 없는 파일처럼 다룬다(`hvm.shared_uids`): 컬렉션에는 내용에서 나온 이름으로, 익명화 사본에는 내용에서 나온 새 UID로 들어간다. 한 폴더 안에서 겹치지 않아도, 컬렉션에 이미 있는 다른 영상과 겹치면 같다(`copy_plan`의 `taken`). v4.9.0이 익명화 사본에 넣은 첫 영상은 제 UID로 들어가 있으므로 그대로 사본으로 본다. v4.9.0이 두 환자를 한 폴더에 넣은 컬렉션에서는 다른 스터디의 파일이 든 폴더를 쓰지 않고 `<이름>_2`부터 새로 만든다(`others_in`). DICOMDIR에는 파일을 고치지 않으므로 UID가 겹친 채로 들어간다
  - 스터디: Study UID까지 같은 두 환자는 한 스터디다. 나누면 PACS에서 ID를 고친 같은 환자의 스터디가 갈라지고 메모와 주석이 떨어진다. 대신 알린다: `_people`이 `file.patient`들에서 목록에 나온 사람 말고 확실히 다른 환자를 골라 `studies()`의 `row['patients']`에 넣는다(없으면 빈 목록). ID가 둘 다 있고 다르면 다른 환자, ID로 알 수 없으면 이름과 생년월일을 보되 표기만 다른 것(한글과 로마자, 띄어쓰기, 일부가 같은 이름)은 같은 사람으로 본다. 표시가 흔하면 아무도 보지 않게 되므로, 애매하면 표시하지 않는 쪽이다 (`_same_patient`와 반대). 뷰어에서 시리즈를 나누고 ROI를 막는 `tell_apart`는 이보다 엄격하다(`_Person.is_not`; 위 "2단계"). 라이브러리에서 시리즈 하나인 것이 뷰어에서는 환자마다 나뉘므로, 썸네일은 그것을 만든 파일(`mid_path`)도 `open_files`로 넘기고 `_focus_series`가 그 파일이 든 줄을 찾는다
- `subdir` = 그 폴더 안에서 스터디 파일 전체의 공통 폴더('/' 구분, '' = 등록 폴더 자체). `_summarise_root`가 스터디별 `MIN(relpath)`/`MAX(relpath)`만으로 계산한다(정렬상 첫·끝 문자열의 공통 접두사 = 전체의 공통 접두사). 시리즈가 하나뿐인 스터디는 그 시리즈 폴더가 `subdir`이 되고, 파일이 여러 가지에 흩어진 스터디는 공통 조상이 된다
- 검사 하나의 파일을 찾는 질의는 `_FILES_OF_STUDY`를 쓴다. `CROSS JOIN`은 SQLite가 `series`부터 찾게 하려는 것이다: 맡겨 두면 그 폴더의 파일을 모두 훑는다 (50만 장에서 검사마다 0.1초. 시험이 질의 계획을 확인한다)
- SQLite WAL + `synchronous=NORMAL`, 스레드마다 연결 하나 (`threading.local`), 쓰기 트랜잭션은 짧게
- 증분 스캔: `os.scandir`로 (크기, mtime)만 비교해 바뀐 파일만 읽음. 폴더별로 `.dcm`이 있으면 `.dcm`만. 400개마다 커밋, 2000개마다 화면 갱신
- **열지 못한 것은 "없다"도 "DICOM 아님"도 아니다.** `read_index_record`는 파일을 열거나 읽지 못하면(`errno`가 있는 `OSError`(pydicom이 스스로 던지는 것에는 없다)와 `MemoryError`) `UNOPENED`를 준다. 스캔은 그런 파일의 행을 건드리지 않으므로 다음 스캔이 다시 읽는다. `scandir`가 실패한 하위 폴더(`shut`)의 파일도 지우지 않고, 등록 폴더 자체를 읽지 못하면 오프라인으로 본다. 개수는 `res['unopened']`로 상태줄과 로그에 나온다. v4.9.2까지는 이런 파일도 "DICOM 아님"으로 적었으므로, `patient`가 NULL인 "DICOM 아님"은 한 번 다시 읽는다
- **폴더를 세는 일(`_count`)은 쓰는 트랜잭션 밖에서 한다** (`_recount`). 큰 폴더에서는 몇 초가 걸리고, 그동안 메모나 주석을 저장하거나 검사를 여는 쪽이 기다린다(20만 장에서 2.9초였다). 세는 사이에 다른 스레드나 창이 같은 폴더를 세어 썼으면 다시 센다: `meta`의 `counted:<id>`가 폴더를 세어 쓸 때마다 하나씩 는다. `file`의 행을 바꾸는 곳은 언제나 `_recount`나 `_summarise_root`로 끝낼 것
- 읽기는 뷰어와 같은 워커 풀을 32개 묶음으로, 동시에 워커 수만큼만 제출 (폴더 열기가 굶지 않게). 풀이 깨지면 스캔 스레드에서 직접 읽음
- UID가 없는 파일은 폴더 단위로 ID를 합성한다 (`_SyntheticIds`: `x2-study-…`/`x2-series-…` = 파일 수·크기 + 첫·가운데·끝 파일 내용 + 환자 ID의 해시). 경로와 무관하므로 폴더를 옮겨도 상태·메모가 남는다
  - 첫 파일만 쓰지 않는 이유: 익명화된 데이터는 첫 슬라이스가 빈 영상이라 증례끼리 같은 경우가 있다
  - 이미 색인된 폴더에 파일이 늘면 기존 행의 ID를 이어 쓴다. 컬렉션에서는 `collection.json`의 `series` 표(시리즈 폴더 → ID)가 먼저다(`_look_up`).
    - **자리와 파일 이름만으로 잇지 말 것**: 다른 환자의 파일이 같은 자리에, 또는 이름이 같은 폴더에 있을 수 있고, 그러면 앞 환자의 메모와 진단이 그 위에 나온다. 시리즈마다 영상 셋의 이름과 `content_id`를 적어 두고(`images`; 스캔이 끝날 때 `_images_to_note`가 읽는다) 폴더의 것이 그 검사인지는 이것으로 본다. 셋인 것은 빈 슬라이스가 두 환자에게서 똑같을 수 있기 때문이다
    - 적힌 자리(`_in_its_place`): 바뀌지 않은 행이 색인에 있거나, 적어 둔 것 가운데 하나라도 그대로이고 그것에 이름이나 번호가 있으면 그 검사다. 이름도 번호도 없으면 셋이 모두 그대로여야 한다. `images`가 없는 것(v4.9.6까지, 또는 막 복사해 아직 읽지 않은 것: `register_copy`가 지운다)은 그 검사의 **어느 시리즈에든** 프로그램이 넣은 그 환자의 파일(`_is_ours`)이 하나라도 있는지로 본다(`_as_copied`). 그 환자인지는 `patients`로, 그것도 없으면(v4.9.6까지) 스터디 폴더의 이름으로 안다(`hvc.is_dir_of`)
    - **한 검사의 환자가 여러 가지로 적혀 있을 수 있다**: 시리즈마다 이름의 표기가 다르거나 한 시리즈에만 이름이 없다. 그래서 복사할 때 원본의 색인에 있는 환자를 모두 `patients`([번호, 이름, 생년월일]의 목록)에 적는다. 한 파일이나 한 시리즈의 이름을 그 검사의 이름으로 삼아 나머지를 가리지 말 것: 한 검사가 둘로 갈라지고, 내보낼 때 한쪽이 말없이 빠진다
    - 이름이 같은 다른 폴더(옮기다가 꺼졌거나 탐색기로 옮겼거나 이전 버전이 `dir`을 줄여 쓴 것): 셋이 모두 그대로이고 그런 폴더가 하나뿐일 때만
    - 그 폴더의 **파일마다** 환자가 그 검사의 환자인지 또 본다(`_one_of`: 번호가 같고, 이름과 생년월일이 다르다고 말하지 않을 것). 아니면 따로 된 스터디이고, 새 ID를 만들 때도 적혀 있던 ID가 다시 나오지 않게 한다(`_not_new`: 계산은 파일 셋만 보므로 같은 값이 나올 수 있다).
    - 프로그램이 넣은 파일은 이름만 다르다고 떼지 않는다: 한 검사 안에서도 띄어쓰기나 한글과 로마자로 다르게 적힌다. 넣은 파일인지는 파일 이름이 SOP UID나 내용의 해시인지로 안다(`_is_ours`; v4.4.0부터 같은 규칙이다. **`file_name`과 `copy_file`이 짓는 이름을 바꾸지 말 것**)
    - UID 없는 검사의 빠진 사본은 언제나 그 검사가 있는 폴더에 넣는다(`_place`). 두 폴더에 나뉘면 다시 등록할 때 갈라진다
    - 한 장씩 늦게 온 폴더는 먼저 온 것이 새 스터디가 되어 있으므로 나머지도 거기에 붙인다: 한 검사가 둘로 갈라지면 안 된다
    - 확실하지 않으면 잇지 않고 적어 둔 것을 `collection.json`에 남긴다(`_may_be_there`). 컬렉션을 목록에서 뺐다가 다시 넣으면 처음부터 다시 본다. 읽지 못한 것이 있어 알 수 없으면 그 파일은 다음 스캔으로 미룬다(`_NotNow`)
  - 같은 등록 폴더 안에 내용이 같은 폴더가 또 있으면 경로를 섞어 다른 스터디로 둔다
  - v4.3까지의 ID(`x-…`, 절대 경로의 해시)는 다음 스캔에서 한 번 다시 읽고 `study_user`를 새 ID로 옮긴다 (`_move_user_entry`)
- **스캔, 다시 읽기, 컬렉션 맞추기는 늦게 끝날 수 있다.** 멈추라고 한 쪽은 15초까지만 기다리므로, 그 사이에 폴더가 목록에서 빠졌거나 모두 지워졌을 수 있다. 폴더에서 읽은 것을 쓰는 곳은 읽기 전에 `_root_now`(경로와 등록 시각)를 적어 두고 `_writing(root_id, root)` 안에서 쓴다: `BEGIN IMMEDIATE` 뒤에 그대로인지 보고 아니면 `_Gone`을 던진다. 번호만 비교하지 말 것: 같은 파일을 v4.9.4까지의 창이 함께 열고 있으면 번호가 다시 쓰인다. 묶음마다 그 파일들의 스터디와 시리즈 행을 다시 쓴다(`first`): 그 사이에 색인만 비워졌으면 시리즈가 없는 파일이 "DICOM 아님"으로 남기 때문이다. 폴더에서 읽은 것이 아니어도 그 폴더에 관해 적는 것(`_drop_parts`의 `parts:<id>`에는 환자 이름이 든 폴더 이름이 있다)은 같은 길로 쓴다. 늦게 끝나 쓰지 않은 스캔은 "추가"를 0으로 알린다
- **폴더의 번호(`root.id`)는 다시 쓰지 않는다** (v4.9.5). 열린 탭(`study:<uid>@<root_id>`)과 같은 파일을 연 다른 창이 옛 번호를 알고 있기 때문이다. `meta`의 `last_root`가 지금까지 준 가장 큰 번호이고 `add_root`가 그다음을 준다. 모두 지울 때도 이것은 남긴다. `root`에 행을 넣는 곳을 새로 만들면 `_note_roots`를 거칠 것
- **목록에서 뺀 것은 파일에도 남지 않는다.** SQLite는 지운 자리를 덮어쓰지 않으므로 `secure_delete`를 켜고(연결마다), 폴더를 빼거나 모두 지운 뒤에는 `_shrink`가 `VACUUM`과 체크포인트로 파일을 새로 쓴다(그래야 이전 버전이 남긴 것도 없어진다). 그동안 창이 멈춘다: 폴더 하나를 빼는 데 50만 장쯤에서 노트북 1초, 데스크탑 4.4초. 다른 창이 쓰고 있으면 1초만 기다린다. 끝내지 못한 것은 `meta`의 `shrink`에 남아(지우는 것과 같은 트랜잭션에서 적는다) 스캔이 끝난 뒤나 다음에 열 때 `tidy`가 마저 한다. `wal_checkpoint`는 못 했을 때도 예외가 아니라 첫 값이 1이다. 내보낸 파일도 `VACUUM`을 거친다
- **지워졌는데 아직 스캔하지 않은 파일**: 검사를 열거나 탐색기에서 열 때 `_find_files` 하나가 자리를 찾는다. `_any_there`가 색인이 아는 파일이 하나라도 있는지 보고(첫 파일, 없으면 폴더마다 목록 한 번), 하나도 없으면 그 폴더를 건너뛰고 다시 스캔한다. 없다는 말은 여기서 이미 했으므로 그 스캔은 조용히 끝난다(`_after_copy`)
- 폴더 겹침: 같은 폴더(`exists`), 이미 등록된 폴더의 하위(`inside`), 상위 폴더 등록 시 하위 폴더 흡수(`merged`, 다시 읽지 않음)

### 이동: 내보내기 / 가져오기
- `root.rel` = 등록 폴더의 경로를 색인 파일이 있는 폴더 기준 상대 경로로도 저장 ('/' 구분, 다른 드라이브면 `''`, 기록 전이면 NULL → 열 때 채움). `ALTER TABLE`로 추가하므로 스키마 버전은 그대로
- 색인을 열 때 `_follow_moved_roots()`: 저장된 절대 경로와 `색인 폴더 + rel`이 다를 때만 디스크를 확인해 폴더를 새 위치로 돌린다 (USB 드라이브 문자 변경, 폴더째 복사). 판단은 `_moved_with()`
  - 새 위치는 **색인이 아는 파일이 거기 있을 때만** 믿는다 (`_holds`: 그 폴더의 파일 8개 중 과반이 같은 크기로 존재). 이름만 같은 폴더, 그리고 항상 존재하는 `.`/`..`을 잘못 잡지 않기 위함
  - 색인 폴더 **옆/위**(`.`, `../…`)에 있던 폴더는 옛 경로가 남아 있으면 그대로 둔다
  - 한 번도 스캔하지 않은 폴더는 색인 폴더 **아래**에 있을 때만 이름으로 따라간다
  - 다른 등록 폴더와 겹치게 되면 옮기지 않는다 (`_overlaps`)
  - 옮기지 않았으면 rel을 고치지 않는다 → 원래 PC에서 USB 사본을 한 번 열어 봐도 힌트가 남고, 다음에 다시 시도
- `Library(path, set_aside=False)`: 프로그램 옆 파일을 열 때 사용. 색인이 아닌 파일이어도 옮기거나 새로 만들지 않고 예외 → 사용자별 색인으로 열고 상태바에 알림. `OperationalError`(잠김·읽기 전용)는 어느 경우에도 "손상"으로 치지 않는다
- `Library.export_to(dest)`: SQLite backup으로 단일 파일 사본(`journal_mode=DELETE`), rel은 사본 위치 기준으로 다시 계산. DICOM은 복사하지 않는다
- `Library.import_from(src)`: 다른 색인 파일을 (`-wal`까지 임시 폴더에 복사한 사본으로 읽어, 원본은 건드리지 않고) 지금 색인에 합친다 — 폴더(겹침 규칙은 `add_root` 그대로), 원본의 스키마 버전이 지금과 같거나 그 사본을 `_upgrade`할 수 있으면(1, 2) 그 폴더의 색인 행(바로 목록에 보임, 이어지는 스캔은 바뀐 파일만. `study_root`는 원본에서 읽지 않고 여기서 다시 계산한다), `study_user`(더 진행된 상태, ★는 OR, 태그는 합집합, 메모는 이쪽 것이 비었을 때만), 주석(`_merge_marks`)
- 화면: `⋯ → 라이브러리 내보내기… / 가져오기…` (`LibraryPage.export_library` / `import_library`). 내보내기 기본 폴더는 프로그램 폴더, 파일 이름은 `PORTABLE_NAME`
- 프로그램 폴더로 내보내면 그 자리에서 그 파일로 갈아탄다 (`LibraryPage.use_library`). 다음 실행부터 그 파일이 열리므로, 갈아타지 않으면 그 사이에 입력한 메모가 옛 색인에만 남는다
- `build.bat`은 `dist`를 지우고 다시 만든다 → `dist`에 내보낸 라이브러리 파일도 지워진다

### 컬렉션 (`hv_collection.py`, `Library`의 collections 부분)
- 디스크: `<위치>\<이름>\collection.json` + `annotations\`(주석) + `환자_검사일_UID해시8\시리즈번호_설명_해시8\SOP해시20.dcm`. 이름은 `safe_name`이 Windows에서 쓸 수 있게 줄인다 (전체 경로 260자 안). 익명화하지 않으므로 폴더 이름에도 환자 이름이 있다
- DB: `root` 행 (`kind='collection'`, `ctype='general'`; 익명화 사본은 아래). 보기 키는 폴더와 같은 `('root', id)`이고, 열기·스캔·검색은 폴더와 같은 경로를 탄다. 컬렉션 때문에 늘어난 스키마 버전은 없다
- **하위 컬렉션** (v4.10) = 같은 컬렉션 안의 실제 폴더. root 하나, `collection.json` 하나를 함께 쓰므로 용도, 익명화 번호, 입력 칸이 갈라지지 않는다. 보기 키는 하위 폴더와 같은 `('dir', id, 'A/B')`이고 위의 보기는 아래를 모두 품는다. 스터디 하나는 한 컬렉션 안에서 **한 자리에만** 있다: 다른 자리에 넣으려 하면 `copy_plan`의 `dir`이 있던 자리를 가리키고 `elsewhere`로 알린다
  - 목록은 `collection.json`의 `folders`(`{경로: {"name": 표시 이름}}`)와 `meta`의 `folders:<id>`. 폴더 이름은 `sub_dir_name`이 다듬으므로 표시 이름과 다를 수 있고(`PI-RADS 4/5` → `PI-RADS 4 5`), 이름 바꾸기는 표시 이름만 바꾼다. 깊이는 `SUB_DEPTH`(3), 경로 길이는 `_SUB_ROOM`(260자 안에 들게)
  - **스터디가 어느 자리에 있는지는 디스크가 정한다**: `sync_collection`은 항목의 `dir`을 파일이 있는 자리로 고친다. 색인이 아는 자리가 디스크에 없으면 고치지 않는다: 다른 PC가 옮긴 것이고 이쪽 색인이 늦은 것이다. 옮기다가 꺼졌거나 탐색기로 옮겼거나, 하위 컬렉션을 모르는 v4.9.6이 `dir`을 `A`로 줄여 써도 그래서 낫는다
  - `folders`가 없는 `collection.json`은 "모두 지웠다"가 아니다(새로 썼거나 이전 버전이 만든 것). 합치기는 `merge_folders`
  - 옮기기(`move_copies`)는 스터디 폴더의 이름 바꾸기 하나와 색인의 `relpath` 고치기다. 복사하지 않고 다시 읽지도 않는다. 열린 파일이 있어 거부되면 그 스터디는 그대로 두고(`stayed`) 알린다. 옮기기 전에 `copies_leaving`으로 뷰어 탭을 닫는다(경로가 바뀐다)
  - 등록한 폴더(원본)에 만든 빈 폴더(`make_folder`)도 `folders:<id>`에 적는다. 색인에는 파일이 없으므로 그러지 않으면 목록에 나오지 않는다. 디스크에서 없어지면 스캔이 뺀다. 원본 폴더에 쓰는 것은 이것뿐이다
- 등록 폴더 **안에** 컬렉션이 있어도 된다: 그 폴더의 스캔은 컬렉션 폴더를 건너뛴다 (`leave_out`). 컬렉션을 품는 상위 폴더를 등록해도 흡수하지 않는다 (`_overlaps(path, kind, others)`)
- 복사 (`copy_studies`, `CollectionCopier` 스레드): `_COPIERS`(6)개씩 스레드로 동시에 한다. `_LARGE`(1.5 MB)부터는 하나씩이다: 하드디스크에서는 2 MB부터 여럿을 같이 읽으면 하나씩 읽는 것보다 30% 넘게 느리다(1 MB는 같다). SSD에서는 큰 것도 같이 읽는 편이 빠르지만, 하나씩이어도 초당 500 MB가 넘으므로 디스크의 종류를 가리지 않는다. 복사가 끝날 때까지 원본이 든 컬렉션도 `busy_with`다(그 사이에 옮기면 읽던 경로가 없어진다). 중지나 쓰기 오류가 나면 시작한 것만 끝내고, 돌아왔을 때는 모두 끝나 있다. 폴더째 복사(탐색기)는 재 보니 더 느리고, 하드 링크는 원본과 사본이 한 파일이 되므로 쓰지 않는다. 임시 이름(`.hv-copy-<RUN><pid>-<순번>.part`)으로 쓰고 다 쓴 뒤 이름을 바꾼다 → 제 이름을 가진 파일은 항상 온전하다. 파일 이름이 SOP UID에서 나오므로 중복은 디스크에서 이름과 색인의 SOP UID로 거른다. 계획을 세운 뒤에 들어온 것은 이름만 같은 다른 영상일 수 있으므로 헤더를 읽어 본다(`_is_copy_of`). 원본 읽기 오류는 그 파일만 실패로 세고(색인한 뒤 크기가 달라진 것도 같다: `known`; 화면은 원본 폴더도 다시 스캔한다. 전에 앞부분만 들어간 사본은 바이트까지 맞춰 보고 바꿔 넣는다: `file['over']`), 컬렉션 쪽 쓰기 오류는 복사를 멈춘다. 여유 공간 200 MB를 남긴다. 끝나면 그 컬렉션만 스캔
  - Windows에서는 다른 프로그램(백신, 백업, 동기화)이 방금 쓴 파일을 열고 있으면 이름 바꾸기가 거부된다. `when_free`가 약 1.5초까지 다시 시도한다. 그래도 안 되면 복사를 멈추고, 남은 `.part`는 `drop_parts`가 지운다. `RUN`은 이번 실행의 표시로, 워커에는 `job['run']`으로 넘긴다 (워커가 import한 모듈의 `RUN`은 다른 값). 그때까지도 잡혀 있어 못 지운 것은 `meta`의 `parts:<id>`에 적어 두었다가 다음 스캔에서 지운다(프로그램을 껐다 켠 뒤에도). 그 밖의 `.part`는 다른 PC가 복사 중일 수 있어 하루가 지난 것만 지운다. 컬렉션이 아닌 등록 폴더에서는 아무것도 지우지 않는다
  - 오류 문구에 `strerror`만 쓴다. 예외 문자열에는 경로(환자 이름)가 들어 있다
  - 스터디 폴더 만들기 → `register_copy` → 파일 순서를 지킬 것. 폴더 없는 항목은 `sync_collection`이 지운다. UID 없는 스터디의 ID는 `collection.json`의 `series` 표에만 있다
- `collection.json` 동기화 (`sync_collection`): 스캔이 끝날 때, 입력 1.2초 뒤, 종료할 때. `meta`의 `manifest:<id>`(마지막으로 맞춘 파일의 sha1)와 `entries:<id>`(그때의 내용)를 기준으로 어느 쪽이 바뀌었는지 판단한다 (`merge_user`: 바뀐 쪽을 따르고, 둘 다 바뀌었으면 메모는 둘 다, 태그는 합치되 어느 쪽이든 지운 것은 뺀다). 파일은 내용이 달라질 때만 쓴다
  - 사용자 입력 칸이 없는 항목(`has_user_part`가 False)은 "비웠다"가 아니라 "모른다"이다
  - 모르는 키는 그대로 둔다 (더 새로운 버전). 읽을 수 없는 파일은 `collection.json.damaged-<시각>`으로 옮기고 새로 쓴다
  - `dir`은 컬렉션 안의 상대 경로만 인정한다 (`entry_dir`, `is_inner`; 하위 컬렉션이 있으면 `A/B/스터디`). 사람이 고칠 수 있는 파일이라 `..`, 절대 경로, 점으로 시작하는 이름을 믿지 않는다. 하위 컬렉션의 경로는 `is_sub`를 거친다(깊이, `annotations`)
  - **경로가 안쪽을 가리켜도 디스크에서는 밖일 수 있다**: 링크, 정션, 안에 놓인 다른 컬렉션(`leads_out`). 익명화 컬렉션이 그렇게 놓여 있으면 원본이 그대로 들어간다. 컬렉션에 쓰거나 옮기는 길을 새로 만들면 디스크를 바꾸기 전에 `keep_in`을 부를 것. 시리즈 폴더도 마찬가지이고(`files_below`는 하나라도 있으면 `OSError`), `annotations`도 본다. 링크 너머와 안에 놓인 다른 컬렉션은 목록에 넣지도(원본이 익명화 사본으로 표시되어 나간다) 읽지도 치우지도 않는다: **Windows의 정션은 `os.path.islink`가 거짓이고, `os.walk`와 `DirEntry.is_dir(follow_symlinks=False)`가 보통 폴더로 여기고 들어간다.** 컬렉션 안을 훑을 때는 `own_folders`나 `is_link`를 쓸 것 (Mac의 심볼릭 링크로는 이 차이가 시험에 나오지 않는다). 등록한 폴더에서는 정션을 따라간다
  - **등록할 때의 컬렉션이 아닐 수도 있다** (드라이브를 바꿔 끼웠거나 백업을 되돌린 것). `collection.json`은 `_manifest`로 읽는다: `type`이 `root.ctype`과 다르면 `OtherCollection`이다. 손상된 파일에서도 `type`을 찾아 보고(`_type_in`), 알 수 없거나 파일이 없으면 색인이 아는 사본이 거기 있을 때만 우리 것으로 본다(`_is_known`). 안의 폴더를 모두 볼 수 있어야 하고, 색인이 모르는 영상이 섞여 있으면 시리즈마다 한 장씩 헤더를 읽어 그 종류의 것인지 본다: 아는 사본 하나가 맞는 것만으로 믿으면, 백업에서 한 장만 되돌린 남의 폴더가 우리 것이 된다. 복사하다 PC가 꺼져 색인에 없는 사본은 그래서 받아들인다. 볼 수 없으면 `OSError`이고 '우리 것'으로 치지 않는다. 답은 `why_away`가 준다: `'other'`(다른 컬렉션), `'unsure'`(알 수 없음), `''`. 앞의 둘이면 `check_root`가 끊긴 폴더로 만들어 스캔, 열기, 내보내기가 모두 막힌다. 잠깐 잠긴 `collection.json`은 `load_manifest`가 0.3초까지 다시 읽어 본다. 종류와 번호가 같은 것끼리 바뀐 것(보통 컬렉션 둘)은 알아보지 못한다. `hvc.load_manifest`를 바로 부르면 원본이 익명화 컬렉션에 들어가는 길이 다시 생긴다
  - 파일 쓰기는 `save_manifest(…, read=읽었을 때의 sha1)`: 바꿔 넣기 직전에 그 사이 바뀌었는지 보고 `ManifestChanged`를 던지면 `_when_settled`가 처음부터 다시 한다(읽기 → 고치기 → 쓰기 전체). 항목을 고치는 것은 `_change_entries`, 하위 컬렉션 목록은 `_change_folders` 하나로 한다. 두 PC 사이의 틈은 줄었을 뿐 0은 아니다(잠금이 없다)
- **지금 색인이 아는 컬렉션이 디스크의 것과 같은지는 `is_current`가 말한다.** `meta`의 `scanned:<id>`는 마지막 스캔 때의 `collection.json`(sha1)이고, 스캔과 이 프로그램이 직접 쓴 것(`_wrote`)만 이것을 옮긴다. 메모를 맞추는 `sync_collection`은 옮기지 않는다: 그것은 파일이 어디 있는지 보지 않기 때문이다. `whole:<id>`는 마지막 스캔이 끝까지 다 읽었는가이고, 아니면 `sync_collection`이 색인에 없는 항목을 지우지 않는다. `is_current`가 다르다고 하면 다른 PC가 넣거나 옮기거나 뺀 것이 있을 수 있으므로
  - `move_copies`, `drop_sub`, `trash_list`는 `Behind`를 던지고 아무것도 하지 않는다. 화면은 `_tell_behind`로 알리고 다시 스캔한다. 지우는 것은 확인 창에서 본 스터디(`uids`)가 지금 그 자리에 있는 것과 꼭 같을 때만이다(`_discard`의 `part`). 컬렉션을 통째로 지울 때는 `check_all_listed`가 디스크에 색인이 모르는 영상이 없는지도 본다. 여기와 `trash_list`에서 무엇이 영상인지는 스캔과 같은 규칙(`_worth_reading`)이다: `.dcm`만 보면 확장자 없는 영상이 남겨진다
  - `copy_into`는 먼저 `_make_sure`에서 스캔하고(읽을 수 없는 폴더나 없어진 하위 컬렉션이면 멈춘다), 줄에서 기다리는 동안 달라진 자리를 `_place`로 다시 정한다. 같은 스터디를 두 하위 컬렉션에 연달아 넣어도 두 벌이 되지 않는 것은 이 때문이다
- 복사와 스캔은 화면과 상관없이 돈다. `full_speed()`(뷰어와 워커마다 한 번)가 창이 뒤에 있을 때 Windows가 프로세스를 느리게 하는 것을 막고(노트북에서 v4.9.6의 복사는 다른 창에 가려지면 2.5배, 최소화하면 3.5배 느렸다. 데스크탑의 Windows 10은 느려지지 않는다. `SetProcessInformation`은 부를 때마다 앞의 것을 지우므로 두 가지를 한 번에 부탁할 것), `staying_awake()`가 도는 동안 절전을 막는다. 진행은 `LibraryPage.working` → `DicomViewer._show_working`이 탭 줄과 창 제목에도 적는다(`%`가 바뀔 때만 온다)
- 빼기 (`trash_list`): 스터디 폴더에 색인이 아는 그 스터디 파일만 있으면 폴더째, 아니면 파일만. 크기나 시각이 색인과 다른 파일, 색인이 모르는 `.dcm`이 있으면 `Behind`다(적어 둔 것만 지워지고 영상은 남는다). 폴더 안을 읽지 못하면(`files_below`가 `OSError`) 모르는 파일이 있는지 알 수 없으므로 보내지 않고 알린다. 그 스터디의 주석 파일도 같이 보낸다. 빼기와 삭제는 모두 `LibraryPage._discard`를 거친다
  - 보내기 전에 `copies_leaving(키 목록, 읽는 중인 future 목록)` 시그널로 그 사본을 연 뷰어 탭을 닫는다 (`_close_sources`; 열어 두면 스크롤이 멈춘다)
  - Windows는 열린 파일이 있는 폴더를 옮기지 않는다. 이미 시작된 읽기는 취소할 수 없으므로 끝나기를 기다린다(최대 `_READ_WAIT` 4.5초): 라이브러리 썸네일(`_thumb_jobs`)과 뷰어의 미리읽기(`_prefetch_reads`, 닫힌 탭의 것 포함). **사본을 읽는 백그라운드 작업을 새로 만들면 이 목록에 넣을 것**
  - 백신처럼 우리가 모르는 쪽이 잡고 있으면 `_BIN_WAITS`(합계 1.2초)만큼 다시 시도한다. 이 시간은 스터디마다가 아니라 작업 전체가 나눠 쓴다 — 휴지통이 없는 위치에서는 모든 스터디가 거부되기 때문
- 이름 바꾸기는 표시 이름만 바꾼다. 폴더 이름을 바꾸면 열려 있는 탭과 다른 PC의 등록이 깨진다
- 기본 위치는 `문서\HwangViewer Library`, 문서가 동기화 폴더(`synced_folder`)면 사용자 폴더 아래. 마지막에 쓴 위치는 `meta`의 `collection_home`
- `+ 폴더 추가…`나 드롭으로 컬렉션 폴더(또는 컬렉션들이 든 폴더)를 고르면 컬렉션으로 등록한다 (`collections_in`)

### 용도와 입력 칸 (`hv_collection.FIELDS`, `study_fields`)
- 컬렉션의 용도: `general` / `research` / `teaching`. 익명화 여부와는 별개다 (`ctype`이 아니라 `root.purpose`와 `collection.json`의 `purpose`). NULL이거나 파일에 없으면 v4.5까지 만든 컬렉션이고 일반으로 본다. 언제든 바꿀 수 있고(컬렉션 우클릭 → 용도), 다른 용도의 입력 내용은 지우지 않고 숨기기만 한다
- 연구: 대상자 번호, 군, 시점, 포함 여부, 제외 사유. 교육(RSNA MIRC 구조): 제목, 병력, 소견, 진단, 감별진단, 토의, 난이도, 분과. 키워드 칸은 따로 두지 않았다 — 태그가 같은 일을 한다
- 칸을 늘리려면 `FIELDS`에 넣고 `lib_f_<이름>`(있으면 `lib_fp_` 예시, 선택지는 `lib_v_`)을 5개 언어로 추가한다. 목록 열로 보이려면 `_FIELD_COLS`, 여러 검사에 한꺼번에 넣을 수 있으려면 `_FIELDS_FOR_MANY`. 이름은 용도끼리도 겹치면 안 된다 (`FIELD_KINDS`가 하나로 합친다)
- 값은 **컬렉션마다** 따로다 (`study_fields`: root_id + study_uid → JSON). 메모·태그(`study_user`)는 검사에 붙지만, 같은 검사가 한 연구에서는 대조군이고 다른 곳에서는 교육 증례일 수 있기 때문. 선택지는 화면 언어와 무관한 영어 단어로 저장한다
- `collection.json`에는 검사 항목의 `fields`. 맞추는 방식은 메모와 같다 (`merge_fields`; 기준은 `entries:<id>`의 `fields`). `fields`가 없는 항목은 "비웠다"가 아니라 "모른다"이고, 글자가 아닌 값은 읽지 않되 그대로 둔다. v4.5.0도 모르는 키를 보존하므로 섞어 써도 된다
- `remove_root`는 그 컬렉션의 값을 지운다. `collection.json`에 남아 있으므로 다시 추가하면 돌아오지만, 드라이브가 빠져 아직 못 쓴 것은 사라진다 → 컬렉션 삭제 창에서 미리 알린다 (`unwritten_fields`). 검사를 뺐다가 다시 넣으면 값이 돌아온다
- 화면: 연구·교육 컬렉션을 볼 때만 상세 칸이 오른쪽으로 옮겨 가고 그 아래에 입력 칸(`_FieldsForm`), 목록에는 해당 열이 나온다 (`_arrange`). 배치를 바꿀 때 창이 커지지 않게 할 것 (시험이 있다): 페이지의 최소 폭은 무엇을 보든 같고(`_least_widths`), 창이 좁으면 왼쪽 트리(270 → 170)와 오른쪽 칸(400 → 필요한 만큼)이 줄어든다(`_fit_columns`). 글자는 0.7초 뒤와 검사를 떠날 때, 선택지는 바로 저장. 저장할 곳은 `_fields_of`(지금 보기가 아니라 칸을 채웠을 때의 컬렉션과 검사)이다
  - 여러 검사를 고르면 `_FIELDS_FOR_MANY`만 쓸 수 있고, 건드린 칸만 모두에 저장된다
  - 전에 쓴 값은 칸 안의 ▾로 고른다. `QCompleter`처럼 입력 중에 뜨는 팝업은 쓰지 않는다 (한글 조합과 부딪힐 수 있다)
- 익명화 컬렉션에서도 입력한 내용은 폴더와 함께 전달된다. 화면에 그 안내가 있다
- 익명화 사본으로 옮기기 (`copy_plan(…, fields_from)` → `_carry_fields`): 보고 있는 컬렉션(또는 '익명화 사본 만들기…'를 누른 컬렉션)에 적은 내용을 **사본의 용도에 해당하는 칸만** 옮긴다. 대상자 번호, 태그, 메모는 옮기지 않는다. `전체` 같은 보기에서 넣으면 어느 컬렉션의 내용인지 알 수 없으므로 옮기지 않고, 보통 컬렉션끼리의 복사에서도 옮기지 않는다
  - 글자 칸은 `hva.found_in_text`로 검사한다: 원본 헤더(`Library._identities`; 그 검사의 모든 파일)의 이름·번호·날짜·병원(줄여 쓴 것 포함: `길동 님`, `가나다대`, `X-990017`의 `990017`), 그리고 연도가 있는 날짜, `N월 N일`, `March 15`, 7자리 이상 숫자, 전화·병리번호, 90세 초과 나이. 검사 수치(`_UNIT`이 뒤따르거나 `_NO_ID`의 말 뒤)와 논문·임상시험 번호는 걸리지 않게 한다. 이름의 일부는 흔한 말과 겹친다(지연, 정상, MIN, YOUNG): 한글 이름은 전체이거나 님·씨가 붙었을 때만, 로마자는 `_WORDS`에 든 말이면 다른 부분과 함께일 때만 걸린다(`_names_in_texts`). 패턴을 고칠 때는 `test_anonymize.Texts`의 두 목록(걸려야 할 것, 걸리면 안 될 것)에 예문을 넣을 것. 하나라도 걸리면 **칸 전체**를 두고 `held_back`으로 알린다(`_LeftOutDialog`의 둘째 표). 원본 헤더를 읽지 못하면 칸을 모두 두고 오고, 다시 넣으면 다시 본다. 연도만 있는 것과 선택지는 옮긴다
  - 알아보지 못하는 것: 별명, 직업, 성을 뺀 이름만 쓴 것(`길동이`), 사는 곳, 다른 사람이나 다른 병원의 이름, 그 환자의 날짜가 아닌 `3/15`(림프절 `3/15`와 구분할 수 없음), 영상 정보와 다른 글자로 적은 이름(DICOM에는 로마자, 글에는 한글). 화면에서 직접 읽어 보라고 안내한다
  - 스터디마다 한 번만. 사본에 `study_fields` 행이나 `collection.json`의 `fields`가 있으면(빈 `{}` 포함) 건드리지 않는다 — 사본에서 지운 내용이 되살아나면 안 된다

### 진단 가리기 (교육 컬렉션)
- 입력 칸 머리의 `진단 가리기`. 교육 컬렉션 전체에 걸리는 스위치 하나이고 `meta`의 `hide_diagnoses`에 남는다 (다시 켜도 가려진 채로 시작한다). 지금 가리고 있는 컬렉션 id는 `LibraryPage._hiding`이고 `reload`에서만 정한다
- 가리는 것: `_ANSWERS`(제목, 소견, 진단, 감별진단, 토의), 검사명, 태그, 메모. 목록의 열, 상세, 입력 칸, 검색(`_visible_text`)에서 모두 빠진다. 병력, 난이도, 분과는 보인다. **그 검사에 대해 새로 보여 주는 것을 만들면 답이 새지 않는지 볼 것** (`test_hiding_diagnoses`의 `visible_text`는 화면의 모든 글자를 읽는다)
- 칸은 비우지 않고 **감추기만** 한다. 비우면 저장 타이머가 빈 내용을 저장한다. 쓰고 있던 칸이 감춰지면 초점을 목록으로 옮긴다(`_cover`). Qt에 맡기면 다음 칸(분과)으로 가서, 목록을 움직이려는 ↓가 분과를 바꾼다
- `답 보기`는 고른 검사 하나에만, 다른 검사를 고를 때까지다 (`_answer_shown`)
- 뷰어: 그 컬렉션에서 연 탭(`study:<uid>@<root_id>`)은 오버레이에서 검사명과 프로토콜명, 탭 툴팁에서 검사명이 빠진다. `hiding_changed` 시그널이 오면 열린 탭 모두 `hides_diagnosis(source)`로 다시 묻는다. 그 컬렉션을 목록에서 빼도 탭은 가려진 채로 둔다(`left_hidden`: 목록에 없는 번호이고 가리기가 켜져 있으면). 용도를 바꾸거나 가리기를 끄면 풀린다
  - 감춘 주석은 `T`를 누를 때까지 나오지 않는다. `DicomPanel.covered`가 `None`이 아니면 그 안의 id(가린 뒤에 이 탭에서 그린 것)만 보인다. 도구를 고르거나 그리기 시작하면 `show_annotations`가 켜지므로 그것만으로는 감춰지지 않는다. 확장 지점의 그림 층, KEY 표시, 복사할 넓이, `모두 지우기`도 `_shows_all()`이나 `covered`를 본다. 영상 위에 새로 그리는 것을 만들면 여기를 볼 것
- **가림은 어느 폴더에서 열었는지(`@<root_id>`)를 따른다.** 같은 검사가 원본 폴더에도 있으므로, 그 컬렉션을 보는 동안에는 다른 폴더로 넘어가면 안 된다. `_only_root()`가 그 컬렉션이면 여는 길(표, Enter, 여러 개, 단추, 메뉴), 썸네일(`_set_series`), 탐색기에서 열기가 모두 `_places()`나 `root_id`로 거기에 묶이고(보기를 바꾼 뒤 70 ms 동안 남아 있는 앞 보기의 썸네일은 제 폴더가 아니라 이 컬렉션에서 연다), 파일이 없거나 오프라인이면 열지 않고 알린다. 컬렉션의 하위 폴더를 보는 동안도 같고, 다른 컬렉션에 넣기와 내보내기도 `_places(row, 고른 곳)`으로 그 컬렉션의 사본만 쓴다. 다른 보기에서는 연결된 다른 폴더에서 연다(`_open_row`: 끊겼거나 파일이 없어진 폴더는 건너뛰고 다음 것을 본다). 스캔이 사본이 없어진 것을 알아도 목록은 더블클릭이 끝날 때까지 옛것이므로(`refresh`), 목록의 행이 아니라 색인에서 받은 파일로 판단할 것. 검사를 열거나 보여 주는 길을 새로 만들면 여기를 거치게 할 것 (`test_a_hidden_case_is_opened_from_its_collection_or_not_at_all`)
- 가리지 않는 것: 컬렉션 이름, 시리즈 이름, `전체 스터디` 같은 다른 보기

### 검사 목록 저장
- 컬렉션 우클릭 → `검사 목록 저장…` (`list_dialog` → `save_list`). 지금 걸린 필터와 상관없이 컬렉션 전체, 검사마다 한 줄. 용도에 맞는 입력 칸이 열로 들어간다. 제외 사유는 제외일 때만
- 익명화 컬렉션의 목록에는 ID, Accession No., 대상자 번호 열이 없다. 이름이 든 파일(보통 컬렉션의 목록, 연결표)은 익명화 컬렉션 폴더 안에 저장하지 못하게 하고, 동기화 폴더면 묻는다
- CSV에서 `=`, `+`, `-`, `@`로 시작하는 글은 앞에 `'`를 붙인다 (`csv_cell`; Excel이 수식으로 실행한다. `collection.json`은 다른 PC에서 올 수 있다). `.xlsx`는 그대로 쓴다

### 익명화 사본 (`hv_anonymize.py`, `Library`의 de-identified copies 부분)
- 컬렉션의 한 종류. `root.kind='anonymized'`, `ctype`과 `collection.json`의 `type`은 `anonymized:<set id>`, `format`은 `hwangviewer-anonymized-collection`. kind와 format을 보통 컬렉션과 다르게 둔 것은 **v4.4.0이 원본을 복사해 넣지 못하게** 하기 위함이다 (그 버전은 폴더로 보고 읽기만 한다). 그래서 "컬렉션인가"는 `kind != 'folder'`로 묻는다
- **익명화 컬렉션의 목록에는 익명화 사본만 있다** (`hva.is_a_copy`: `PatientIdentityRemoved`, `DeidentificationMethod`의 앞 둘, 번호의 모양, 이름 전체와 ID가 같음, 생년월일이 없음, 세 UID가 `2.25.`). 이름과 UID의 모양만 보면 그런 원본이 사본으로 나간다. 다른 것은 스캔이 `_NOT_A_COPY`로 적는다: 파일이 있다는 것만이고 누구인지는 적지 않는다. 개수는 `res['foreign']`으로 알린다. v4.9.6까지는 모두 사본으로 올렸으므로, **이 버전이 사본임을 본 행만 있는 것으로 친다**: 그런 행의 글 하나가 빈칸(`_SEEN`)으로 시작한다. 파일은 `file.patient`(JSON으로는 같다), 검사는 `study.referring`, 시리즈는 `series.body_part`(둘은 화면에 나오지 않는다)이고, 이전 버전은 그렇게 쓰지 않으며 언제나 행 전체를 새로 쓴다. **검사는 그 폴더의 파일, 시리즈, 검사 행에 모두 표시가 있어야 목록에 나온다**(`_IS_LISTED`). 파일만 보면 안 된다: `study`와 `series`의 행은 폴더가 함께 쓰므로, 같은 UID의 원본이 제 이름을 써 놓았으면 사본만 골라도 그 이름이 표와 파일 이름으로 나간다. 밖에 있는 사본(이름과 번호가 같은 것)은 이 두 행을 바꾸지 않고(`_write_rows`), 표시는 컬렉션을 스캔할 때만 붙는다: 밖에서 날짜나 검사명을 고친 사본의 것이 컬렉션의 목록에 나왔다. 일부만 확인한 검사를 보여 주어도 안 된다: 못 읽은 한 장이 말없이 빠진 채 나간다. 나오지 않는 검사는 어디에도 나오지 않고 다음 스캔이 그 검사의 파일을 모두 다시 읽는다(한 장만 정해 읽으면 그것이 잠겼을 때 이름이 돌아오지 않는다). 몇 건인지는 `roots()`의 `n_waiting`과 `res['waiting']`이고 컬렉션 이름 옆에 나온다. 컬렉션 전체를 내보내거나 표로 만들 때는 먼저 묻는다. 검사 하나의 파일을 꺼내는 질의에는 `_FILES_OF_STUDY`(목록에 나오는 검사의 것만)를, `study_root`를 읽는 질의에는 `_IS_LISTED`를 쓸 것. `_ROWS_OF_STUDY`는 확인한 행이 어디에 있는지만 볼 때(`_study_dir`, 넣을 때의 `have`) 쓴다. 색인을 열 때 고쳐 쓰는 방법으로 돌아가지 말 것: 다른 창이 색인을 잠그고 있거나 이전 버전이 행만 쓰고 끝났으면 원본의 이름이 목록과 표로 나간다. 오프라인이거나 `collection.json`이 잠긴 동안에도 나가지 않아야 하므로, 읽기 전의 행을 보여 주지도 말 것. 비어 보이는 까닭은 화면이 알리고(`waits_to_be_read`), 그동안은 `collection.json`의 항목을 지우거나 컬렉션을 통째로 지우지 않는다. 그런 검사가 든 하위 컬렉션도 지우지 않는다. 내보내기는 파일을 쓰기 직전에 또 본다(이유 코드 `original`). 그 컬렉션의 파일을 색인에 넣는 길을 새로 만들면 `is_a_copy`를 거칠 것. `anonymize`가 쓰는 것을 바꾸면 **지금까지의 사본도 통과하게** 여기를 고칠 것
- **원본을 그대로 복사해 넣는 길이 있으면 안 된다.** `copy_plan`/`copy_into`가 `_anon_key`로 갈라지고, 키(연결표)가 없는 라이브러리에서는 `NoLinkingKey`로 거부한다
- 연결표: `anon_set`(set_id, 앞글자, 날짜 처리, 비밀값)과 `anon_study`(set마다 원본 스터디 → 번호, 옮긴 일수, 새 UID, 환자 정보). **`library.db`에만 있고** 재스캔·색인 재생성으로 되살릴 수 없으므로 `_INDEX_TABLES`에 넣지 말 것. 목록에서 빼거나 컬렉션을 지워도 남고, `wipe`에서만 지운다. 내보내기는 DB 전체라 따라가고, 가져오기는 `_merge_linking`
- 번호: `앞글자-001`부터. 이 라이브러리의 번호와 그 컬렉션 색인에 있는 번호 중 가장 큰 것 다음 (다른 PC가 넣은 것과 겹치지 않게). `collection.json`의 폴더 이름에 있는 번호도 세고(파일보다 먼저 적힌다), 쓰는 순간에 다시 본다(`_NumberTaken`). 이 라이브러리가 모르는 스터디에 같은 번호가 있거나, 넣을 스터디가 이미 다른 번호나 다른 날짜로 들어 있으면(`_is_copy_with`: 폴더 이름과 색인으로 본다) `R_NUMBERED`로 뺀다: 라이브러리를 가져오면 풀린다. 두 연결표가 다르면 `_merge_linking`이 사본과 맞는 쪽을 남긴다. 가져와 보니 한 번호를 두 환자가 쓰고 있으면(`is_shared`) 새 검사에는 새 번호를 준다. 같은 환자인지는 `_same_patient` — 애매하면 다른 사람으로 본다 (두 사람을 한 번호로 합치는 쪽이 더 나쁘다)
- 번호를 되돌리는 것(`undo_anonymous`)은 그 스터디의 파일을 **모두 살펴봤고** 넣을 것이 없었을 때뿐이다. 중지나 오류로 끝난 스터디는 번호를 그대로 가진다. 번호가 다음 환자에게 가면 두 사람이 한 번호가 된다
- UID: `2.25.` + HMAC-SHA256(set의 비밀값, 원본 UID) 앞 128비트. 정해진 값이라 다시 넣어도 파일 이름이 같아 중복이 걸러지고, 비밀값 없이는 되짚을 수 없다
- 규칙: PS3.15 2026e 표 E.1-1을 `_ACTIONS`에 태그 목록으로 넣어 둠 (pydicom 사전에 없는 태그도 포함). `X/Z/D`처럼 고르는 항목은 보통 영상이면 첫째, 기능 그룹이 있는 다중 프레임이면 마지막. 표에 없는 것: 이름·날짜·LT/ST/UT/UR과 사전에 없는 태그는 지움, `_ALSO_REMOVED`, UI는 바꿈(클래스·코드 체계 UID 제외). 표를 새 판으로 바꿀 때는 `PROFILE`과 시험의 개수(653)도 고칠 것
- 남은 정보 검사: 그 파일에서 모은 이름 조각·번호·날짜(`_identifiers`)와 그 검사의 다른 파일에 적힌 이름과 번호(`job['names']`)를 남은 글자 항목에서 찾아 그 항목을 지우고(`_drop_leaks`), 쓴 파일을 다시 읽어 한 번 더 본다(`_passes`). 통과 못 하면 파일을 남기지 않고 실패로 센다. 우리가 써 넣는 문구는 검사에서 빼야 한다(`_NOT_SEARCHED`; 환자 이름이 `PATIENT`인 자료가 전부 실패한 적이 있다)
- 빼는 영상(`why_not`): 화소 없음, `BurnedInAnnotation=YES`, 캡처(SOP Class, ConversionType, ImageType, 설명), `_PLAIN_MODALITIES`에 없는 종류, 컬러, 화소 안 오버레이. 초음파(`is_ultrasound`)는 이 규칙보다 먼저 갈라진다(아래). 이유 코드는 `SKIPPED`(검사 전체를 넣지 않는 `R_NUMBERED`와 `R_UNREAD`도), 화면 문구는 `lib_an_r_<코드>`. 태그가 **있는지가 아니라 값이 있는지**(`_filled`)로 판단한다: Philips MR은 모든 영상에 빈 `ConversionType`을 넣어 두므로, 있는지만 보았을 때는 전부 캡처로 빠졌다
- 실행: `anonymize_files`를 8개씩 워커 풀에 (`_read_in_batches`의 `work`). 워커가 시작한 묶음은 취소되지 않으므로 `settle=True`로 부른다: 중지, 오류, 풀 고장, 예외 어느 경우에도 실행 중인 묶음을 기다려 그 결과까지 센 다음 끝난다 (**복사가 끝났다고 알린 뒤에 파일이 써지면 안 된다**). 컬렉션 쪽 쓰기 오류는 예외가 아니라 `(errno, 문구)`로 돌려준다 — 예외로 올리면 풀이 깨진 것으로 처리된다
- 색인과 파일의 Study/SOP UID가 다르면 실패로 센다 (색인한 뒤 다른 환자 파일로 바뀐 경우). 화소가 모자란 파일도 같다(`_is_cut_short`): 새로 쓰면 온전한 파일처럼 보인다. 보통 컬렉션의 복사도 끝이 잘린 파일은 실패로 센다(`hvd.is_cut_short`). 길이만 본다: 헤더와 화소 항목의 길이를 파일의 크기와 맞춰 보는 것이고, 압축된 화소 안의 손상은 모른다. 거의 모든 파일은 `_ends_with_its_pixels`에서 끝난다: 헤더까지 읽으면 복사만큼 걸려, 빠른 SSD에서 초당 10,000장이 2,250장이 된다. 규칙을 고치면 pydicom의 견본 파일로 다시 볼 것(정상 파일이 하나도 걸리지 않아야 한다)
- 익명화된 스터디는 색인에서 별개의 스터디다. `미확인` 보기에서는 뺀다 (`row['anonymous']`). 마지막 사본 경고는 원본 UID로 찾는다 (`originals`)

### 초음파 익명화 사본 (v4.8.1; `hv_anonymize.py`의 Pictures of an ultrasound screen, `hv_review_ui.py`)
- 초음파 영상은 이름이 찍힌 화면 그림이다. `image_regions`(파일의 `SequenceOfUltrasoundRegions`)가 준 사각형 밖을 검게 지우고, **사람이 결과를 본 영상만** 넣는다. **보지 않은 초음파가 들어가는 길을 만들지 말 것**
- 복사는 두 번 돈다. 첫 번째: `why_not`이 `REVIEW`를 주면 워커는 쓰지 않고 `_about_review`(지울 영역, 파일의 크기와 수정 시각, 프레임 수)를 돌려주고, 이것이 `res['review']`에 모인다. CT·MR은 이때 들어간다. `LibraryPage._review`가 창을 띄우고, `_add_reviewed`가 확인한 것만으로 계획(`copy_plan`)을 **새로 만들어** 두 번째 복사를 한다. 확인하는 사이에 번호가 다른 환자에게 갔을 수 있기 때문이다. 두 번의 결과는 합쳐서 끝에 한 번만 알린다 (`enqueue(…, before)`, `_together`). 첫 번째가 중지나 오류로 끝났으면 창을 띄우지 않는다. 마지막 묶음 도중의 중지도 중지다: 확인할 것이 남아 있으면 `cancelled`로 끝낸다. 확인하는 사이에 원본이 옮겨지고 그 폴더를 다시 읽었으면 새 계획에 그 영상이 없다. 확인했는데 계획에 없는 것은 실패로 센다
- **화면에 보이는 것과 쓰는 것은 같은 함수(`erased_frame`)와 같은 사각형에서 나온다.** 한쪽만 고치지 말 것. 두 번째 복사 때 파일이나 영역이 확인했을 때와 다르면 실패로 센다. 화면에 나온 프레임마다 `_digest`(손으로 지우기 전, 밝히기 전의 화소)를 `Item.shown`에 적어 두었다가 `_erase`가 쓰기 직전에 대조한다. 하나라도 다르거나, 화면에 나온 프레임이 하나도 없으면 실패로 센다. 쓴 파일은 다시 풀어 밖이 검은지 본다(`_is_black`; 클립은 세 프레임). 둘 다 헤더의 rescale을 적용하지 않은 값(`_stored`)을 본다: 적용하면 검은 0이 0이 아닐 수 있다
- 확인 창의 밝기: 저장된 값 그대로 보인다. 다만 회색 영상에서 파일의 W/L이 더 밝게 보이라고 하면 그만큼 밝힌다(`_white`, `erased_picture`). 값이 0~15뿐인 영상이 검게 나와 글자를 놓치는 일을 막으려는 것이다. W/L을 그대로 적용하지 않는 것은 잘려 나간 밝기에 글자가 숨을 수 있기 때문이다. 쓰는 화소는 바뀌지 않는다
- 영역이 없거나, 하나라도 영상 밖으로 나가거나, 그래픽(5)뿐이면 `regions`로 뺀다. 영역이 화면 거의 전부(97%)면 지운 것이 없으므로 창에 주의 문구가 나온다(`_hardly_erased`)
- 압축은 openjpeg의 `encode_buffer`로 JPEG 2000 무손실. pydicom의 인코더를 거치지 않는 것은 spec에 숨은 import를 늘리지 않으려는 것이다. 색은 RGB로 풀어 `YBR_RCT`로 쓴다. 원본이 손실 압축이었으면 `LossyImageCompression`을 `01`로 남긴다
- 두 번째 복사는 파일 하나씩, 워커의 절반으로 한다(`run`의 `long`). 클립 하나에 수십 초가 걸리므로 중지는 파일로 알리고 그동안 풀이 꺼지지 않게 한다: `_watched` (내보내기와 같이 쓴다)
- 보지 않은 프레임: `Item.shown`에 없는 프레임이 하나라도 있는 클립(`in_part`)이 있으면 `넣기` 단추(`_add`)가 묻는다. **`그대로 넣기`를 직접 눌렀을 때만 넣는다**: Esc, Enter, 그냥 닫힌 것은 모두 `마저 보기`이고 안 본 프레임부터 재생한다(`_look_at`, `Item.start`). 막지 않는 것은 수천 프레임짜리 클립이 있기 때문이다. 그렇게 넣은 사본의 `DeidentificationMethod`는 `… looked at in part`로 끝난다. 묻는 곳은 단추이지 `accept()`가 아니다
- 밝혀 보기(`B`, `_brighter`)는 화면에 그릴 때만 거치고 `_digest`와 상관이 없다. 0은 0이고 1은 이미 40이다: 검지 않은 것이 검게 보이면 안 된다. 밝은 쪽을 너무 누르면 거기 있는 글자가 흐려지므로 감마 하나로 바꾸지 말 것
- 확인 창: **그려진 프레임만 본 것이다.** `Item.shown`에 넣는 곳은 `_on_painted` 하나이고, `_Canvas.paintEvent`가 부른다. 키를 누르고 있거나 막대를 끌면 그리기 전에 다음 프레임으로 가기 때문이다. 재생도 지금 프레임이 그려진 뒤에 넘어간다. 앞에 다른 창이 있는 동안(`_covered`: 이 창의 질문, 뒤에서 끝난 복사나 내보내기의 알림, 다른 프로그램을 쓰는 동안)과 창이 화면에 없는 동안(최소화, `isExposed()`가 거짓, 화면 밖으로 옮긴 것)에는 켜지지 않고 클립도 넘어가지 않는다. 늘 위에 있는 다른 프로그램의 창이 일부를 가린 것은 알 수 없다. 질문이 닫히는 순간에 도착한 그림도 세면 안 되므로 `_asking`은 답을 처리한 뒤에 끈다: 들어가는 것은 질문을 띄우기 전에 본 것이다. 여기에 창을 더 띄우면 같은 순서로 할 것. 그림과 헤더는 워커가 읽고, 워커가 없거나 죽으면 이 프로세스의 스레드가 읽는다. **어느 쪽이든 사본을 쓸 때와 같은 해독기(pylibjpeg)여야 한다. 빠르다고 여기서 Qt로 풀지 말 것**: 그렇게 했을 때, 첫 스캔이 깨진 progressive JPEG에서 확인 창에는 흰 띠에 가려 보이지 않던 글자가 사본에 남았다. (지금은 창에도 사본과 똑같이 나오지만, 그런 글자는 아주 어두워 놓치기 쉽다. 손상된 파일을 확실히 알아볼 방법은 없어서 README에 깨져 보이는 영상은 빼라고 적었다) Qt를 쓰지 않으므로 1024×768 JPEG 한 장에 노트북에서 약 50 ms가 걸린다. 워커 8개로 초당 40~98장, 배터리(EcoQoS 흉내)로는 초당 17~25장이라 그때는 큰 클립이 느리게 재생된다. 색 변환을 표로 바꾸거나 더 많이 미리 읽어도 빨라지지 않는다. 워커에 맡기는 함수는 `hv_anonymize`에 둘 것 (`hv_review_ui`에 두면 워커가 Qt를 불러온다). 닫을 때 아직 읽는 중인 것은 `reading()`으로 `_thumb_jobs`에 넘긴다. 키는 목록이 아니라 `QShortcut`이 받는다. Enter로는 넣지 않는다. 재생 타이머는 `PreciseTimer`여야 한다 (기본 타이머는 Windows에서 초당 30장이 21장이 된다)

### 저장된 필터
- `meta`의 `filters`(JSON 목록): 이름, 보기, 검색어, 기간(일 수), 종류. 보기가 폴더면 **경로**로 저장한다 (뺐다가 다시 등록한 폴더는 번호가 다르다). 그 폴더가 등록돼 있지 않으면 `view`가 None이고 화면에 나오지 않지만 지우지는 않는다. 색인 위치 이동(`_follow_moved_roots`)과 가져오기(`_merge_filters`)는 `_filters_moved`로 경로를 고친다
- 화면: 필터를 누르면 보기를 바꾸고 검색란·기간·종류 단추를 **그 조건으로 채운다** (`_set_conditions`). 따로 숨은 조건은 없다. 지금 쓰는 필터 이름은 `_applied` 하나이고, 사용자가 조건을 바꾸면 비운다(`_on_conditions`; 조건은 남는다). 필터를 쓰는 중에 다른 보기를 고르면 조건도 비운다
- 트리의 보기 키는 `('saved', 이름)`이지만 `_view`에는 절대 들어가지 않는다 (그 필터의 보기가 들어간다)
- `_on_source_changed`는 트리의 `currentItemChanged` 안에서 불린다. 여기서 트리를 다시 만들면 안 된다
- 책갈피 단추(`save_act`)는 저장할 조건이 있고 같은 필터가 없을 때만 보인다. 보일 때 최소 폭이 늘지 않도록 검색란의 최소 폭을 고정했다
- 개수(`_count`)는 진단을 가린 컬렉션이면 보이는 글자만으로 센다. 아니면 개수로 답이 샌다
- 종류 단추는 많은 것부터 7개인데, 지금 조건에 든 종류는 드물어도 자리를 준다 (`_rebuild_mod_chips`)

### 검사 내보내기 (`hv_export.py`, `hv_nifti.py`)
- 흐름: `_export_plans`(화면) → `Library.export_plan`(검사 하나의 파일 목록) → `_ExportDialog` → `CollectionCopier.export` → `Library.export_studies` → `hv_export.export`. 컬렉션 복사와 같은 스레드·같은 줄에서 차례로 돈다. 읽는 동안 그 컬렉션은 `busy_with`라서 빼기·삭제가 막힌다
- **우리가 만들지 않은 것은 지우지 않는다**: 시작할 때 `in_the_way`를 다시 확인하고(`error='taken'`), 다 못 만들었을 때 지우는 것은 `os.mkdir`로 우리가 만든 `DICOM` 폴더뿐이다. 이 순서를 바꾸지 말 것
- 컬렉션 폴더 안으로는 내보내지 않는다 (그 컬렉션의 검사로 색인된다)
- DICOMDIR (`_export_dicom`): 파일은 그대로 복사한다(`hvc.copy_file`). Implicit VR이거나 파일 헤더가 없으면 Explicit VR LE로 다시 쓰고 읽어서 확인한다(`_reencode`). 색인의 SOP UID와 다르면 실패(그 사이 다른 환자 파일로 바뀐 경우). UID가 없는 파일(`nouid`)과 제조사 전용 SOP Class(`private`)는 뺀다. 목록은 pydicom의 `FileSet`을 쓰지 않고 `write_directory`가 직접 쓴다: 파일을 다시 열지 않고 워커가 돌려준 항목만으로 만든다. 비어 있으면 안 되는 값(환자 ID, Study ID, 번호)은 목록에만 채우고 파일은 고치지 않는다
- 일부만 된 DICOM 폴더는 지운다. 받는 사람이 전체로 알기 때문이다. NIfTI는 끝난 시리즈가 남는다(시리즈 하나는 전부 아니면 없음). 다른 프로그램이 잡고 있어 끝내 못 지운 것은 `res['left']`에 넣고 화면에서 알린다(`lib_ex_remains`): 환자 영상이 말없이 남으면 안 된다. 창을 닫은 뒤이거나 프로그램이 죽으면 알릴 수가 없으므로, 내보내기는 시작할 때 `meta`의 `exports`에 적고 남은 것이 없거나 사용자가 안내를 보면 지운다. 남아 있는 기록은 다음 실행 때 한 번 알린다(`unfinished_exports`; 임시 폴더의 `alive` 파일이 10초 안에 갱신됐으면 다른 창이 아직 하는 중이라 건드리지 않는다; `alive`를 만든 **뒤에** `exports`에 적을 것 — 거꾸로면 그 사이에 켠 창이 진행 중인 작업을 끝난 것으로 보고 임시 폴더를 지운다)
- NIfTI: **위치가 확실할 때만 쓴다.** 아니면 `LEFT_OUT`의 이유로 빼고 알린다. 간격이 다르거나 기울어진 것을 보정하지 않는다. 화소는 저장된 값 그대로이고 rescale은 헤더에(`scl_slope`), 슬라이스마다 다르면 float32로 계산해 넣는다. 축 방향은 dcm2niix와 같다
- `.bvec`는 방향이 환자 좌표로 적힌 자료(표준 태그, Siemens, Philips)만. GE·Canon은 영상 좌표라 검증 없이 넣지 않았다. 가중 볼륨 중 하나라도 방향이 없으면 쓰지 않는다 (0을 채우면 텐서 계산이 조용히 틀린다)
- Philips MR: 우리 값은 화면 표시값(dcm2niix의 `-p n`)이고 dcm2niix의 기본값(`-p y`)은 신호 자체의 배율(2005,100E)까지 적용한 값이다. 그 비를 `series.csv`의 `philips_factor`에 적는다 (`_philips_factor`; 볼륨 안에서 하나로 정해지지 않으면 비운다)
- 폴더·파일 이름은 대상자 번호나 환자 ID와 날짜, ASCII만. 환자 이름은 이름에도 파일에도 넣지 않는다
- 한 시리즈가 몇십 초 걸릴 수 있다. 워커에 중지를 알리는 것은 임시 폴더의 파일(`job['stop']`)이고, `export_studies`의 감시 스레드가 만든다. 이 스레드는 NIfTI를 만드는 동안 풀이 유휴로 종료되지 않게 `get_executor`도 불러 둔다. NIfTI는 워커의 절반만 쓴다(`half`): 그 사이 검사를 열 수 있어야 한다. 진행률도 이 스레드가 올린다: 워커가 임시 폴더의 `pace-<pid>`에 만드는 중인 시리즈가 파일 몇 개만큼 됐는지 적고(`hv_nifti._teller`), `_Progress`가 끝난 것과 더한다. 숫자가 뒤로 가지 않게 한다
- 빼는 이유를 늘리면 `lib_ex_r_<코드>`를 5개 언어로 추가 (시험이 확인)
- 내보내는 중에 창을 닫으면 묻는다 (`DicomViewer.closeEvent` → `LibraryPage.may_close`)
- 확인한 방법: 공개 팬텀 자료 17종(Siemens, Philips, GE, Canon, Toshiba, UIH의 CT·MR)에서 화소(`-p n` 기준)·affine·b-value·방향을 dcm2niix와 비교하고 `philips_factor`를 곱한 값은 `-p y`와 비교, DICOMDIR은 pydicom `FileSet`과 dcmtk(`dcmdump`, `dcmmkdir`)로 확인. 변환 규칙을 고치면 다시 비교할 것

### 화면 (`hv_library_ui.py`)
- 왼쪽: 빠른 보기(전체/오늘/최근 7일/미확인/★) + 폴더 목록(개수, 오프라인 표시), 스캔 진행, `+ 폴더 추가…`, `⋯`(전체 재스캔, 색인 다시 만들기, 내보내기/가져오기, 라이브러리 데이터 모두 지우기, 지금 쓰는 색인 파일 경로)
- 폴더 계층: 등록 폴더를 펼치면 스터디가 들어 있는 하위 폴더가 디스크 구조 그대로(스터디 폴더까지, 그 아래 시리즈 폴더는 제외) 자연 정렬로 나온다. 보기 키는 `('quick', key)` / `('root', id)` / `('dir', id, 'a/b')` (트리에는 `('saved', 이름)`도 있다). 하위 항목은 펼칠 때만 만든다(`_attach_dirs` → `_fill_dirs`, 노드는 `_DirNode`), 펼친 상태는 `_expanded`에 두고 목록을 다시 만들 때 복원. 하위 폴더는 등록 대상이 아니라 필터일 뿐이다(우클릭: 다시 스캔 = 등록 폴더 전체, 탐색기에서 열기)
- 위치 열과 검색에 하위 폴더 이름이 들어간다 (`등록폴더 › 하위 › 폴더`) — 익명화돼 환자 이름이 같은 데이터도 폴더 이름으로 찾을 수 있다
- 열의 경계를 끌 때: 남는 폭을 가진 열(`_Header.filler`, 검사명)보다 **오른쪽**의 열은 왼쪽 경계로 넓힌다(`_left_edge_at`, `_pulled`). Qt의 방법대로 오른쪽 경계를 끌면 그 열이 늘어난 만큼 검사명이 줄어 경계가 제자리에 있고 앞의 열이 반대로 움직인다. 연구·교육 컬렉션은 남는 폭을 가진 열이 없어 Qt의 방법 그대로다
- 목록의 열: `검사명`이 남는 폭을 갖고, 창이 좁으면 메모와 위치가 먼저 줄어든다(`_fit_table`, `_GIVING_WAY`; 둘 다 상세에 나온다). `검사명`은 252px(`_DESC_WIDTH`) 밑으로 줄지 않고, 모자라면 가로로 스크롤한다. 나머지 열은 값에 필요한 폭(`_WIDTHS`)이고, 제목이 더 길면 그만큼 넓어진다(`_fit_titles`; 언어마다 다르다). 200% 배율의 노트북(목록 1118px)에서 다섯 언어 모두 스크롤 없이 들어가지만, 영어와 스페인어는 12px밖에 남지 않으므로 열을 더 넓히면 거기서 스크롤이 생긴다. 정렬 화살표는 제목 위에 그린다(`_Header`) — 옆에 두면 끝 글자를 가린다. 경계를 끄는 동안에는 `dragged`가 그리기 전에 폭을 맞춘다. 사용자가 폭을 바꾼 열은 건드리지 않는다. 연구·교육 컬렉션은 고정 폭에 가로 스크롤
- 위: 검색(여러 단어 AND, 이름·ID·설명·메모·태그 등), 기간 칩, 모달리티 칩(있는 것만)
- 아래: 시리즈 썸네일(더블클릭 → 그 시리즈가 활성 패널), 상세(상태, ★, 태그, 메모 700 ms 자동 저장, 위치). `_memo_timer`가 도는 동안은 메모가 아직 색인에 없는 것이다: 저장하지 못하면 다시 걸어(10초) 그때나 검사를 떠날 때 저장한다
- 여러 환자의 파일이 섞인 검사(`row['patients']`): 환자 이름 앞의 삼각형(`_warning_pixmap`)과 툴팁, 상세의 주황색 줄(`d_mixed`; 좁아서 잘리므로 다른 환자만 적는다. 여러 검사를 고르면 몇 건인지). 다른 환자의 이름과 ID로도 검색된다. 그 줄이 나올 때 창이 커지지 않도록 메모 칸의 높이에서 그만큼 뺀다(`_fit_memo`; 메모를 가린 동안에는 빈 줄을 남겨 둔다). 줄이는 것이 먼저다: Qt는 위젯을 보이는 순간 창의 최소 크기를 다시 정한다. 줄의 높이는 고정한다: `QLabel`의 높이는 글자의 종류(한글, 로마자, 빈 글)에 따라 다르다
- 맨 왼쪽 위 칸(상태 열의 제목)은 정렬이 아니라 모두 선택이다 (`_Header.all_wanted` → `_select_all`; 목록에 보이는 것만). 칸의 오른쪽 끝은 폭 조절로 남겨 두었다. 상태순 정렬은 제목 우클릭 메뉴(`_header_menu`)
- 컬렉션에 끌어다 놓기(`_SourceTree._collection_at`): 줄에 꼭 맞추지 않아도 된다. `컬렉션` 제목은 첫 컬렉션, 마지막 줄 아래 세 줄(`_SLACK`)까지는 마지막 컬렉션으로 본다. 그보다 아래와 폴더 위는 받지 않는다 (복사하지 않고 놓을 자리). 어디로 들어갈지는 테두리로 보인다. 고른 줄은 `_StudyTable.chosen`으로 읽는다: `selectedIndexes`나 `selectedRows`는 2만 줄에서 0.5초 넘게 걸린다. 끌 때 따라오는 것은 작은 표시다(`_StudyTable.startDrag`): Qt에 맡기면 고른 줄 전체의 그림이 놓을 곳과 테두리를 가린다
- 키: `Enter` 선택한 스터디 열기(여러 개면 탭 하나씩, 한 번에 `_OPEN_MANY_MAX`=6개까지, 포커스 행이 마지막에 열려 화면에 남음), 더블클릭 = 그 행만(두 번째 단추를 **뗄 때** 연다. `Ctrl` 같은 글쇠와 함께면 Qt가 누를 때 연다: 누를 때 열면 클릭한 뒤 바로 끄는 것과 구별할 수 없다. `_StudyTable`). **여는 것은 언제나 누른 검사다**: 뗄 때까지 다른 검사가 선택됐거나 초점이 떠났으면 열지 않고, 받는 쪽은 `open_current`가 아니라 `open_study(uid)`를 부른다(썸네일도 같다: 방향키나 보기를 바꾼 뒤 70 ms 동안은 앞 검사의 썸네일이다. 그래서 그 썸네일의 폴더 `root_id`도 넘기고 거기서만 연다. 지금 보는 컬렉션이 진단을 가렸으면 그 컬렉션에서만이다), `Esc` 검색 지우기, 표에서 글자 입력 → 검색 (`Backspace`는 검색어 끝 글자 지우기), `Ctrl+F`
- 표에서 한글(입력기) 입력: 편집할 것이 없는 표는 Qt가 입력기를 꺼서 첫 글자가 영문으로 들어온다. `eventFilter`가 표의 `InputMethodQuery`에 `ImEnabled=True`로 답해 입력기를 켜 두고, `InputMethod` 이벤트의 commit/preedit을 `_compose_search`가 검색란 끝에 넣는다 (조합 중인 글자는 `_ime_tail`). 조합이 끝나면(commit 있고 preedit 없음) 포커스를 검색란으로 넘긴다
  - **조합 중에는 표에서 포커스를 옮기거나 표를 숨기면 안 된다** — 음절이 깨지고 입력기가 꺼져 키가 죽는다. `ㄱ`은 어떤 검사와도 맞지 않으므로, `_update_stack`은 `_composing_on_list()`인 동안 "조건에 맞는 검사 없음" 화면으로 바꾸지 않고 빈 표를 둔다. 조합이 끝나면 `_compose_search`가 `_update_stack`을 다시 부른다
  - 합성 `QInputMethodEvent`는 숨겨진 표에도 도착한다. 그래서 테스트는 단계마다 표가 보이고 포커스가 있는지를 확인한다 (이벤트만 보내는 테스트는 실제 입력기의 실패를 잡지 못했다)
  - 한글 상태에서는 표 위의 `W`도 `ㅈ`으로 검색에 들어간다 (뷰어 전환은 탭 클릭 또는 영문 상태에서 `W`)
- `W`는 창 단위 `QAction` 단축키. 입력란에서는 글자로 들어간다. 라이브러리 화면에서는 뷰어 전용 액션(T, R, X, P, Space…)을 꺼 둔다 (`_viewer_actions`)
- 도움말(`hv_help.py`): 단축키, 단추, 메뉴를 바꾸거나 더하면 여기도 고칠 것. `test_help`가 메인 창의 단축키와 도움말의 키를 비교하지만, 패널이나 라이브러리가 직접 받는 키와 글의 내용은 알아보지 못한다. 단추 이름은 `{lib_…}`로 적어 화면의 글자를 그대로 가져온다. 열려 있는 창은 `_stack`이 바뀔 때 따라간다
- 문자열은 `STRINGS`(ko/en/es/ja/zh, 키 `lib_*`)에 있고 시작할 때 `_TRANSLATIONS`에 합쳐진다. 언어를 추가하면 여기도 추가 (테스트가 키 일치를 검사)
- 뒤에서 일어나는 일(스캔, 늦게 끝난 읽기)로 목록을 다시 만들 때는 `reload`가 아니라 `refresh`를 부른다: 단추가 눌려 있거나 메뉴가 열려 있거나 더블클릭의 두 번 사이면 기다렸다가 한다. 그 사이에 목록이 바뀌면 두 번째 누르기가 새 클릭이 된다. 사용자가 한 일에는 `reload`
- 스캐너 시그널은 워커 스레드에서 emit → GUI 스레드 슬롯. QPixmap은 GUI 스레드에서만. 대기하던 시그널은 `shutdown()` 뒤에도 도착하므로, 색인을 읽거나 타이머를 켜는 슬롯은 `_closed`를 먼저 볼 것

### 남은 단계
라이브러리로 따로 남은 것은 없다. 임상 흐름(4.x)은 v4.9.3으로 마감했다. 그 뒤의 후보는 `docs/ROADMAP.md` 5절의 "4.x 뒤의 임상 후보"에 있다

## v4.1 주요 신기능 (v3.1 대비)

- **멀티패널 그리드** — ViewerGrid: 1×1~3×3 레이아웃, 자동 선택 + 수동 선택(_LayoutPicker)
- **SeriesSidebar** — 왼쪽 사이드바에 시리즈 목록 + 썸네일, 더블클릭으로 패널 로드
- **LoadingWindow** — 4단계 진행 스플래시 화면 (stage별 프로그레스바)
- **GroupSyncManager + SyncBadge** — 멀티패널 슬라이스 동기화, 클릭으로 그룹 토글
- **BValueOverlay** — DWI 멀티-b-value 자동 감지 + 필터 드롭다운
- **어노테이션** — 거리 측정(캘리퍼), 화살표, 텍스트, ROI 통계; 드래그 이동 (v4.9부터는 위 "주석과 대표 영상")
- **_AreaSelector** — Ctrl+Alt+C로 ROI 직사각형 선택 → 클립보드 복사
- **i18n** — LocaleManager: 한국어/영어/스페인어/일본어 지원
- **크로스 레퍼런스** — 멀티패널 클릭 시 십자선 동기화
- **패닝 모드(P)** — Shift+드래그로 패널 위치 조정 (간격/오버랩)
- **레이아웃 상태 유지** — 레이아웃 변경 시 W/L·줌 상태 복원

## 실행 환경
- Windows (개발/배포 대상)
- Python 3.10+
- `pip install pydicom pyqt6 numpy pylibjpeg` (라이브러리 색인은 표준 라이브러리 `sqlite3`만 사용)

## 배포
- `build.bat` 실행: 가상환경 생성 → 의존성 설치 → PyInstaller 빌드
- `HwangViewer.spec` 기준 단독 EXE 생성 (~39 MB). 쓰지 않는 Qt 부품은 spec의 `_UNUSED`가 뺀다 (남기는 플러그인: `qwindows`, 스타일, 쓸 수 있는 그림 형식인 `qjpeg`·`qtiff`·`qwebp`·`qico`·`qicns` — 저장 창에서 이름에 `.tif`를 직접 쓰면 그 형식으로 저장된다). 그림 형식이나 Qt 모듈을 새로 쓰면 여기부터 볼 것
- 시작 시간은 EXE를 `%LOCALAPPDATA%`(`%TEMP%` 포함) 밖에 두고 더블클릭해서 잰다. 그 안에서 켜면 AhnLab Safe Transaction이 처음 보는 DLL마다 0.5~0.9초씩 검사해서 훨씬 느리고(뺀 부품이 없던 빌드는 4.5초가 19초가 됐다), `explorer.exe <EXE>` 명령으로 띄우면 백그라운드로 취급돼 세 배쯤 느리다
- `build.bat onedir`: `dist\HwangViewer\` 폴더 + `dist\HwangViewer-win64.zip` (실행 시 %TEMP% 압축 해제가 없어 시작이 빠름)
- UPX 끔 (Qt DLL UPX 압축은 백신 오탐·시작 지연의 흔한 원인)
- Windows 파일 버전 정보: spec이 `APP_VERSION`을 읽어 생성
- Hidden imports: pydicom, pydicom.pixels.decoders.*, pylibjpeg, libjpeg, openjpeg, numpy
- Excludes: tkinter, matplotlib, scipy, pandas, PIL, PySide6, PyQt5, torch, onnxruntime, tensorflow (임상판은 research, anthropic, openai, httpx도)
- C extension / .pyd 추가 시 spec 파일도 같이 수정 필요
- `hv_*.py`는 `dicom_viewer.py`가 import하므로 PyInstaller가 자동으로 포함 (spec 수정 불필요). 새 모듈이 들어간 one-file EXE 빌드는 Windows에서 확인함 (2026-12-25)
