"""One decision per utterance. Never retry a partially executed task on another engine."""
import re
from . import planner, questions

NEGATIVE = re.compile(
    r"不要|(?<!识)别|不用|不许|不想|无需|不需要|先不|暂不|取消(?!勾选|静音)|停止|算了|如果|假如|万一|"
    r"\b(?:do not|don['’]t|never|stop|cancel|if|without|not)\b", re.I)
QUESTION = re.compile(
    r"怎么|如何|为什么|怎样|能否|是否|什么意思|[吗呢？?]$|^(?:what|why|where|how|when|is|are|does|can)\b", re.I)
AMBIGUOUS = re.compile(
    r"(?:点击|点开|选中|打开|关掉|关闭|点|选择|操作|处理)(?:一下)?(?:它|那个|这个|那里|这里|一下)?$|"
    r"^(?:click|open|select)(?: (?:it|that|this))?$", re.I)
SCREEN = re.compile(
    r"^(?:电脑任务[，,：: ]+|(?:请|帮我|麻烦|先|替我|给我|你)*\s*(?:点击|点开|点一下|勾选|取消勾选|双击|右击|右键|滚动|滑动|拖动|滚到|向[上下左右]滚|往[上下左右](?:翻|滑|滚)))"
    r"|(?:屏幕|页面|网页|窗口|界面|按钮|对话框|表单|菜单|当前页|这页|右上角|左上角|右下角|左下角|标签页).*(?:选中|点|放大|缩小|总结|整理|概括|分析|翻译|滚|填|打开|选|按|切换|搜索|搜一下|找|读|看|拖)"
    r"|(?:总结|整理|翻译|概括|分析|放大|缩小|选中|点|读出|看看|看下|查看|看一下|识别|填写|滑到|滚到).*(?:屏幕|网页|页面|窗口|界面|按钮|菜单|表单|对话框|这页|当前页|标签页|角落)"
    r"|(?:打开|切换到|启动).{1,40}(?:然后|再|并|，|,|去|里|中|上|帮我|\s).*(?:搜索|搜一下|搜一搜|查找|点击|勾选|双击|填写|放大|缩小)"
    r"|^(?:在|用|帮我在|请在).{1,30}(?:里|中|上|浏览器|chrome|safari).*(?:搜索|搜一下|查找|点击|勾选)"
    r"|^(?:please )?(?:click|double.click|right.click|scroll|drag|zoom|check the box|select the|fill in|summari[sz]e (?:this|the current)|read (?:this|the current))\b"
    r"|\b(?:open|launch) .+ (?:and|then) (?:search|click|select|scroll|find)\b", re.I)


def route(text, apps):
    if not isinstance(text, str) or not text.strip() or len(text) > 16000:
        return "clarify", "请说出一条完整指令。"
    raw = text.lstrip()
    phrase = raw.strip().rstrip("。！!.").strip()
    if questions.split_question(text) is not None:
        return "standard", text
    # Do not normalize, split or inspect quoted dictation, even when it
    # contains words like "click", "send" or "don't".
    literal = re.match(r"^(?:请|帮我|请帮我)?(?:输入|写入|打字)[:：]?", raw)
    english = re.match(r"^(?:please )?(?:type|dictate)(?:[:：] ?| )", raw, re.I)
    if literal or english:
        body = raw[(literal or english).end():]
        if not body.strip():
            return "clarify", "要输入什么文字？"
        return "local", planner.local_plan("输入：" + body, apps, {})
    if re.match(r"^(?:请)?在[^，。]{1,40}(?:里面|里|中)(?:输入|写入)", raw):
        plan = planner.local_plan(raw, apps, {})
        if plan:
            return "local", plan
        return "clarify", "请说明应用和要输入的文字。"
    polite_request = re.match(r"^(?:能不能|可以|能)帮我", phrase)
    if polite_request:
        phrase = phrase.rstrip("吗？?")
    phrase = re.sub(r"^(?:请帮我|麻烦帮我|麻烦你|能不能帮我|可以帮我|能帮我|帮忙|请你|帮我|请|麻烦)\s*", "", phrase)
    phrase = re.sub(r"(?:好吗|好不好|可以吗|行吗|吧|呗|一下吧)[？?]?$", "", phrase)
    if phrase == "取消静音":
        return "local", planner.local_plan("取消静音", apps, {})
    if re.match(r"^(?:输入|写入|打字)", phrase):
        body = re.sub(r"^(?:输入|写入|打字)[:：]?", "", raw[raw.index(phrase):], count=1)
        if body.strip():
            return "local", planner.local_plan("输入：" + body, apps, {})
        return "clarify", "要输入什么文字？"
    if NEGATIVE.search(phrase):
        return "clarify", "已保留现状。请单独说出要执行的动作。"
    if questions.route(phrase)[0] == "lookup" or QUESTION.search(phrase):
        return "standard", "提问，" + phrase
    if AMBIGUOUS.fullmatch(phrase) or questions.AMBIGUOUS_TARGET.fullmatch(phrase):
        return "clarify", "请说出具体的应用、按钮或操作目标。"
    candidate = re.sub(r"^(?:please\s+)?(?:open|launch|switch to)\s+", "打开", phrase, flags=re.I)
    candidate = re.sub(r"^(?:给我)?(?:打开|启动|调出)一下\s*", "打开", candidate)
    candidate = re.sub(r"^(?:把|将)(.+?)(?:给我)?(?:打开|调出来|启动)$", r"打开\1", candidate)
    candidate = re.sub(r"^(?:帮我)?(?:把)?(?:音量|声音)(?:调|设置)?到", "音量调到", candidate)
    known = planner.local_plan(candidate, apps, {})
    if known:
        # Send needs current focus, not the cached welcome snapshot.
        if any(step["op"] == "dialog.send" for step in known["steps"]):
            return "standard", candidate
        return "local", known
    if phrase in {"声音大一点", "声音小一点", "调大音量", "调小音量"}:
        return "standard", phrase
    if SCREEN.search(phrase):
        return "desktop", text
    if len(text) > 2000:
        return "standard", text
    return "auto", text
