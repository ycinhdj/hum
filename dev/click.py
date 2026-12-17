"""Which Bar rows react to a click: prints the seek command each row would send."""
import asyncio
from hum.tui import HumApp, Bar

async def main():
    app = HumApp()
    async with app.run_test(size=(60, 30)) as pilot:
        await pilot.pause(3)
        sent = []
        app.cmd = lambda *a: sent.append(a)
        for y in range(5):
            sent.clear()
            await pilot.click(Bar, offset=(30, y))
            print(y, sent)
asyncio.run(main())
