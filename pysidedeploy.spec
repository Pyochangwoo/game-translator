[app]
title = GameTranslator
project_dir = src/game_translator
input_file = src/game_translator/__main__.py
exec_directory = build/phase18/nuitka
project_file =
icon =

[python]
python_path = .venv/Scripts/python.exe
packages = Nuitka==4.1.1,ordered-set==4.1.0,zstandard==0.25.0
android_packages =

[qt]
qml_files =
excluded_qml_plugins =
modules = Core,Gui,Widgets
plugins = platforms,imageformats,styles

[android]
wheel_pyside =
wheel_shiboken =
plugins =

[nuitka]
macos.permissions =
mode = standalone
extra_args = --output-filename=GameTranslator.exe --windows-console-mode=attach --msvc=14.3 --disable-cache=all --report=build/phase18/reports/nuitka-compilation-report.xml --include-package=game_translator --include-package-data=game_translator --include-package=paddle --include-package-data=paddle --include-package=paddleocr --include-package-data=paddleocr --include-package=paddlex --include-package-data=paddlex --include-package=alembic --include-package=sqlalchemy --include-module=cv2 --include-module=pywintypes --include-module=win32api --include-module=win32con --include-module=win32cred --include-module=win32gui --include-module=win32process --include-module=win32ui --include-distribution-metadata=alembic --include-distribution-metadata=paddleocr --include-distribution-metadata=paddlepaddle --include-distribution-metadata=paddlex --include-distribution-metadata=sqlalchemy --include-qt-plugins=platforms,imageformats,styles --noinclude-qt-translations

[buildozer]
mode = debug
recipe_dir =
jars_dir =
ndk_path =
sdk_path =
local_libs =
arch =
