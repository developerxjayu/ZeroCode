"""Exercise the keyless outside services for real and report what each returned."""

import asyncio
import sys
import tempfile
from pathlib import Path

import httpx

from zerocode.config import AIConfig
from zerocode.providers import ModelInfo, Provider
from zerocode.providers.adapters import describe_thinking
from zerocode.providers.catalog import SECTIONS, Catalog
from zerocode.tools import web
from zerocode.tools.base import ToolContext

failures = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        failures.append(name)


async def main():
    folder = Path(tempfile.mkdtemp())
    data = await Catalog(folder).load()
    check("models.dev download", bool(data), f"({(folder / 'models-catalog-v2.json').stat().st_size if data else 0} bytes kept)")
    for kind, section in SECTIONS.items():
        provider = Provider(kind, kind, kind, "https://h/v1")
        found = [describe_thinking(provider, ModelInfo(i), e) for i, e in data.get(section, {}).items()]
        found = [f for f in found if f]
        levels = sorted({tuple(f["levels"]) for f in found}, key=len)
        check(f"catalogue {kind}", any(f["levels"] for f in found),
              f"models={len(found)} adjustable={sum(f['supported'] for f in found)} level sets={levels}")

    async with httpx.AsyncClient(timeout=30) as http:
        listed = (await http.get("https://openrouter.ai/api/v1/models")).json()["data"]
    reasoning = [m["reasoning"] for m in listed if isinstance(m.get("reasoning"), dict)]
    efforts = {tuple(r.get("supported_efforts") or ()) for r in reasoning}
    check("openrouter reasoning metadata", any(efforts), f"models={len(reasoning)} effort sets={list(efforts)[:8]}")

    ctx = ToolContext(folder, folder / "data", AIConfig())
    for name, backend in (("ddgs library", web._duckduckgo), ("built-in DuckDuckGo", web._duckduckgo_html)):
        try:
            result = await backend(ctx, "python textual framework", 3)
            results, source = result if isinstance(result, tuple) else (result, "built-in")
            check(name, bool(results), f"via {source}: {[r['url'] for r in results][:3]}")
        except Exception as error:
            check(name, False, f"{type(error).__name__}: {error}")

    # Shows why a search was refused, if it was.
    search = web.library()
    if search:
        try:
            print("library alone:", len(search(timeout=15).text("python", max_results=3,
                                                                backend="duckduckgo")), "results")
        except Exception as error:
            print(f"library alone: {type(error).__name__}: {error}")
    status, text = await web._post(ctx, web.DUCKDUCKGO_URL, {"User-Agent": web.USER_AGENT},
                                   data={"q": "python", "b": "", "l": "us-en"})
    print(f"page: status={status} parsed={len(web.parse_duckduckgo(text))} "
          f"result__a={text.count('result__a')} challenge={'anomaly-modal' in text}")

    page = await web.WebFetchTool().run({"url": "https://example.com/"}, ctx)
    check("web_fetch", page.ok and "Example Domain" in page.output)
    return 1 if failures else 0


sys.exit(asyncio.run(main()))
