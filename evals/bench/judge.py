"""Judge requests, cached on disk so that scoring a run again costs nothing."""

import hashlib
import json
from pathlib import Path

from gemini import Gemini


class Judge:
    def __init__(self, gemini: Gemini, model: str, folder: Path) -> None:
        self.gemini, self.model, self._folder = gemini, model, folder

    async def ask(self, parts: list[dict]) -> dict:
        request = json.dumps([self.model, parts], ensure_ascii=False, sort_keys=True)
        path = self._folder / f"{hashlib.sha256(request.encode()).hexdigest()}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        answer = await self.gemini.json(self.model, parts)
        self._folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
        return answer
