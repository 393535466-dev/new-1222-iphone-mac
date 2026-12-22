"""The local Qwen3-VL supplies 0..1000 coordinates. OpenSkydive consumes pixels."""
from dataclasses import fields
import re

from open_skydive.agent import reply
from open_skydive.desktop import Desktop, Observation
from open_skydive.app import load_prompt


def local_prompt():
    # Keep the upstream task protocol, screen-injection rules and permission
    # gates. Remove examples requiring the optional, unconfigured Dexter server.
    prompt = load_prompt()
    sections = re.split(r"(?m)^# ", prompt)
    omitted = {"Dexter", "Keep the queue full", "Selecting a pointer target",
               "Writing pointer instructions", "Examples"}
    prompt = "# ".join(s for s in sections if s.partition("\n")[0] not in omitted)
    prompt = re.sub(r"(?m)^- `pointer`:.*$", "", prompt)
    prompt = prompt.replace("A GUI model called Dexter moves the mouse.", "")
    prompt = prompt.replace("Coordinates are pixels of the screenshot you got.",
                            "Coordinates are normalized integers from 0 to 1000 on each axis.")
    prompt = prompt.replace("in pixels of the screenshot you got", "in normalized coordinates")
    return prompt + """
# Local desktop
Only use visible controls. Use press_key for keyboard shortcuts. Use click, drag, move or scroll
for mouse work. The pointer tool is unavailable. Use normalized coordinates from 0 to 1000
relative to the current screenshot. Top left is (0,0), center is (500,500), bottom right
is (1000,1000). Observe the next screen before acting on newly revealed controls.
Answer in the user's language. Request confirmation before a consequential action.
Example click at the center:
{"kind":"submit","plan":[{"item":"click target","done":false,"id":"g1","instruction_ids":["1"]}],"actions":[{"id":"c1","tool":"click","x":500,"y":500,"button":"left","count":1,"plan_item_id":"g1"}]}
"""


def pixel(value, size):
    if not 0 <= value <= 1000 or size < 1:
        raise ValueError("Position outside the normalized screenshot")
    return round(value * (size - 1) / 1000)


def frame_action(action, frame):
    if action.tool == "confirm":
        return action.model_copy(update={"action": frame_action(action.action, frame)})
    if action.tool not in ("click", "drag", "move", "scroll"):
        return action
    coords = {"x": pixel(action.x, frame.width), "y": pixel(action.y, frame.height)}
    if action.tool == "drag":
        coords.update(to_x=pixel(action.to_x, frame.width), to_y=pixel(action.to_y, frame.height))
    return action.model_copy(update=coords)


class LocalObservation(Observation):
    @property
    def state(self):
        return super().state.replace("are pixels of this frame", "are normalized from 0 to 1000 on each axis")


class LocalDesktop(Desktop):
    def observe(self, wait_s):
        raw = super().observe(wait_s)
        args = {f.name: getattr(raw, f.name) for f in fields(Observation)}
        # Preserve the original frame cache and stale-frame checks.
        args["fetch_frame"] = raw.capture
        return LocalObservation(**args)

    def convert(self, session, replies, observation):
        return super().convert(session, [frame_action(a, observation.frame) for a in replies], observation)

    def look(self, look, observation):
        if look is not None:
            w, h = observation.frame.width, observation.frame.height
            x, y = pixel(look.x, w), pixel(look.y, h)
            look = reply.Look(x=x, y=y, w=max(1, pixel(look.x + look.w, w) - x),
                              h=max(1, pixel(look.y + look.h, h) - y))
        return super().look(look, observation)


def local_schema():
    """Valid flat examples. The full upstream reply validator remains authoritative."""
    plan = [{"item": "select target", "id": "g1", "done": False, "instruction_ids": ["1"]}]
    return {"examples": [
        {"kind": "submit", "plan": plan, "actions": [
            {"id": "a1", "tool": "click", "x": 500, "y": 500,
             "button": "left", "count": 1, "plan_item_id": "g1"}]},
        {"kind": "edit", "set": [], "remove": ["a1"]},
        {"kind": "ask", "text": "Which window?"},
        {"kind": "continue"},
        {"kind": "stop_batch"},
        {"kind": "say", "text": "Checking the result."},
        {"kind": "finish", "plan": [dict(plan[0], done=True)], "text": "Target selected."}
    ]}
