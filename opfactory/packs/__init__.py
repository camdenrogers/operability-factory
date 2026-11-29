from .base import Detection, FileEdit, InstrumentPlan, LanguagePack, PackError
from .python import PythonPack

# One entry per supported language. Add a pack here to support another language.
PACKS: dict[str, LanguagePack] = {p.language: p for p in [PythonPack()]}


def pack_for(language: str) -> LanguagePack | None:
    return PACKS.get(language)


__all__ = ["PACKS", "Detection", "FileEdit", "InstrumentPlan", "LanguagePack", "PackError", "pack_for"]
