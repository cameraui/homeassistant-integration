from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
SOURCE = ROOT.parent / "locales" / "locales"
TARGET = ROOT / "custom_components" / "cameraui"


def main() -> None:
    # the layout Home Assistant wants, with the key of the text at each place
    layout = json.loads((ROOT / "scripts" / "texts.json").read_text("utf-8"))
    english = read_texts("en")
    write(TARGET / "strings.json", fill(layout, english, english))
    for folder in sorted(SOURCE.iterdir()):
        if folder.is_dir():
            write(
                TARGET / "translations" / f"{folder.name}.json",
                fill(layout, read_texts(folder.name), english),
            )


def read_texts(language: str) -> dict[str, str]:
    texts: dict[str, str] = {}
    for file in sorted((SOURCE / language).glob("*.json")):
        collect(json.loads(file.read_text("utf-8")), file.stem, texts)
    return texts


def collect(node: dict[str, Any], prefix: str, texts: dict[str, str]) -> None:
    for name, value in node.items():
        if isinstance(value, dict):
            collect(value, f"{prefix}.{name}", texts)
        else:
            texts[f"{prefix}.{name}"] = value


def fill(
    layout: dict[str, Any], texts: dict[str, str], english: dict[str, str]
) -> dict[str, Any]:
    return {
        name: fill(value, texts, english)
        if isinstance(value, dict)
        else texts.get(value, english[value])
        for name, value in layout.items()
    }


def write(path: Path, content: dict[str, Any]) -> None:
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    main()
