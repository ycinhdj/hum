"""Headless smoke test: drive the TUI with Textual's pilot and dump the screen as text."""
import asyncio, sys
from hum.tui import HumApp

def dump(app):
    # plain text of the current screen
    from rich.console import Console
    lines = []
    for y in range(app.size.height):
        strip = app.screen._compositor.render_full_update().strips if False else None
    con = Console(width=app.size.width, record=True, file=open("/dev/null","w"), color_system=None)
    return app.export_screenshot()

async def main(w=int(sys.argv[1]) if len(sys.argv) > 1 else 52, h=int(sys.argv[2]) if len(sys.argv) > 2 else 30):
    app = HumApp()
    async with app.run_test(size=(w, h)) as pilot:
        await pilot.pause(2)
        steps = sys.argv[3:] or []
        for s in steps:
            if s.startswith("type:"):
                await pilot.press(*list(s[5:]))
            elif s.startswith("sleep:"):
                await pilot.pause(float(s[6:]))
            else:
                await pilot.press(s)
            await pilot.pause(0.3)
        await pilot.pause(1)
        print(screen_text(app))
        import os
        out = os.environ.get("SHOT")
        if out:
            app.save_screenshot(filename=os.path.basename(out) + ".svg", path=os.path.dirname(out))

def screen_text(app):
    out = []
    for y in range(app.size.height):
        strip = app.screen._compositor.render_strips()[y] if hasattr(app.screen._compositor, "render_strips") else None
        out.append("".join(seg.text for seg in strip) if strip else "")
    return "\n".join(out)

asyncio.run(main())
