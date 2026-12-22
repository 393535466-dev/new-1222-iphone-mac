"""Exercise the real OpenSkydive Task + local VLM with an isolated synthetic screen."""
import asyncio
import io
import os
from pathlib import Path
import sys
import time
from unittest.mock import Mock

os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from PIL import Image, ImageDraw
from open_skydive import app as sky
from open_skydive.desktop import Frame, Rect
from sky_bridge import local_only
from sky_coordinates import LocalObservation, frame_action, local_prompt, local_schema


class Canvas:
    """Entirely in memory. No Mac, input driver or screen APIs are constructed."""
    def __init__(self, w, h, x, y):
        image = Image.new("RGB", (w, h), "white")
        ImageDraw.Draw(image).rectangle((x-60, y-60, x+60, y+60), fill="red")
        data = io.BytesIO()
        image.save(data, "JPEG")
        self.frame = Frame(data.getvalue(), Rect(0, 0, w, h), w, h, lambda: True)
        self.received = []

    def open(self):
        pass

    def observe(self, wait):
        time.sleep(wait)
        return LocalObservation(lambda: self.frame, self.frame.rect, False, None, (), None, (), (),
                                "none", (), "unavailable, disabled")

    def board(self):
        return ()

    def batch_finished(self):
        return True

    def look(self, *args):
        pass

    def submit_actions(self, actions, observation):
        self.received.extend(frame_action(a, self.frame) for a in actions)

    append_actions = submit_actions

    def apply(self, reply, observation):
        if reply.kind == "submit":
            self.submit_actions(reply.actions, observation)

    def stop_batch(self):
        pass

    def close(self):
        pass


async def run(w, h, x, y):
    cfg = sky.Settings.load()
    if not local_only(cfg):
        raise ValueError("Local model required")
    desktop = Canvas(w, h, x, y)
    record = Mock()
    conversation = sky.Conversation(local_prompt(), local_schema())
    def trace(kind, **kw):
        if "error" in kw or "note" in kw or "text" in kw:
            print(str(kind), str(kw.get("error", kw.get("note", "")))[:300], str(kw.get("text", ""))[:330],flush=True)
    record.event.side_effect = trace
    model = sky.Model(cfg, record)
    task = sky.Task(desktop, model, conversation, cfg.timings, record,
                    max_calls=cfg.max_model_calls, lookahead_steps=cfg.lookahead_steps,
                    pointer_notices=sky.PointerNotices())
    assert task.send(sky.Instruction("test", "在测试画布中单击红色方块中心。", None), None)
    start = time.monotonic()

    async def pump():
        async for event in task.run():
            if event.kind in ("question","notice","finish","error"):
                print(event.kind,event.text[:250],flush=True)
            if desktop.received:
                task.stop()

    async def monitor():
        while not desktop.received and time.monotonic() - start < 70:
            await asyncio.sleep(.05)
        task.stop()

    await asyncio.gather(pump(), monitor())
    assert desktop.received, "no action returned"
    click = desktop.received[0]
    assert click.tool == "click", click.tool
    print(f"{w}×{h} target=({x},{y}) click=({click.x},{click.y}) elapsed={time.monotonic()-start:.1f}s", flush=True)
    assert abs(click.x - x) <= 60 and abs(click.y - y) <= 60, "missed the square"


async def main():
    for case in [(640, 400, 170, 145), (1280, 800, 936, 550), (960, 540, 600, 180)]:
        await run(*case)


if __name__ == "__main__":
    os.chdir(Path.home() / ".palm-skydive/upstream")
    asyncio.run(main())
