.PHONY: sync upsert-mods gui test installer download unzip clean-cache

STARDEW_MODS := $(HOME)/Library/Application Support/Steam/steamapps/common/Stardew Valley/Contents/MacOS/Mods

MODS ?= mods.txt
DEST ?= $(STARDEW_MODS)

sync:
	uv sync

upsert-mods: sync
	uv run python install_list.py --mods-file "$(MODS)" --dest "$(DEST)"

gui: sync
	uv run python nexus_downloader.pyw

test: sync
	uv run python tests/test_engine.py

# Windows only, needs Inno Setup 6
installer: sync
	uv run --with pyinstaller python installer/build.py

# Legacy collection.json workflow
download: sync
	uv run python download_mods.py

unzip: sync
	uv run python unzip_mods.py

clean-cache:
	rm -rf downloaded_mods
