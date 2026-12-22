"""Route explicit voice questions without widening the command planner's authority."""
import asyncio
import re

import aiohttp

from . import planner

MAX_ANSWER_CHARS = 120
MAX_ANSWER_POINTS = 3
QUESTION_PREFIX = re.compile(r'^\s*提问(?:一下)?[\s，,：:、。]*')
REQUEST_PREFIX = re.compile(r'^(?:(?:请|麻烦)?帮我|请)\s*')
ACTION_START = re.compile(
    r'^(?:先\s*)?(?:(?:把)?(?:声音|音量)|打开|启动|切换到|隐藏|退出|关掉|关闭|访问|'
    r'调大|调小|静音|取消静音|播放|暂停|下一首|上一首|输入|发送|复制|粘贴|'
    r'回车|按|点击|删除|找|查找|读取|运行)'
)
AMBIGUOUS_TARGET = re.compile(
    r'(?:(?:把|将)(?:它|这[个款]|那[个款])(?:打开|关了|关掉|关闭|退出|隐藏)|'
    r'(?:打开|关掉|关闭|退出|隐藏)(?:它|这个|那个))'
)
METHOD_QUESTION = re.compile(r'怎么|怎样|如何|是否|能否|能不能|吗[。！!]*$|[？?]')
ANSWER_INSTRUCTION = f'''你是掌控的简短问答助手。只输出 JSON 对象 {{"points":["内容"]}}。
简单问题只用一句。涉及多个相关子问时，每个子问各用一句，最多{MAX_ANSWER_POINTS}条。
目标每条35字以内。所有文字、标点、快捷键和换行加起来最多{MAX_ANSWER_CHARS}字。
直接给所需动作或结论。优先用系统菜单和按钮，快捷键用短写（如 ⌘C）。除非明确问命令，避免给终端命令。
不要加标题、编号、问候或额外建议。用户要求长篇时也只给核心步骤。答案要说完，不能漏掉相关子问。
你不能联网、看屏幕、访问电脑的文件或执行电脑动作。无法核实实时信息或本机状态时要说明。
如果用户请求操作电脑但缺少具体对象，只问最关键的一句。不得声称已经执行操作。'''


class AnswerTooLong(ValueError):
    """The model could not fit a complete answer within the display budget."""


def split_question(text):
    match = QUESTION_PREFIX.match(text)
    return text[match.end():].strip() if match else None


def route(question):
    compact = re.sub(r'[\s？?。！!]', '', question).casefold()
    if not compact:
        return 'clarify', '你想问什么？可以说“提问，Mac 怎么截图”。'
    if len(question) > 12000:
        return 'clarify', '请把问题缩短一些，一次围绕一个主要目标。'
    if re.fullmatch(r'(?:现在|当前)?(?:mac|电脑)?(?:现在|当前)?的?(?:音量|声音)(?:是)?(?:多少|多大|百分之几)', compact):
        return 'lookup', 'volume.get'
    if re.fullmatch(r'(?:mac|电脑)?(?:现在|当前)?的?(?:前台|正在用的?|用的|打开的)(?:是)?(?:哪个|什么)(?:应用|软件)', compact):
        return 'lookup', 'apps.front'

    prefix = REQUEST_PREFIX.match(question)
    command = question[prefix.end():].strip() if prefix else question
    if AMBIGUOUS_TARGET.fullmatch(command.rstrip('。！!')):
        return 'clarify', '你想操作哪个应用？请说出应用名称。'
    if prefix and ACTION_START.match(command) and not METHOD_QUESTION.search(command):
        return 'action', command
    return 'answer', question


def reply(decision, message, *, source='local'):
    return {'decision': decision, 'message': message, 'steps': [], 'source': source}


def read_reply(operation, result):
    if result['ok']:
        if operation == 'volume.get':
            value = result['data'].get('value')
            if type(value) in (int, float) and 0 <= value <= 1:
                message = f'当前音量 {value:.0%}'
                if result['data'].get('muted') is True:
                    message += '（已静音）'
                return reply('reply', message)
        if operation == 'apps.front':
            app = result['data'].get('app')
            if isinstance(app, dict) and isinstance(app.get('name'), str) and app['name'].strip():
                message = '当前应用是' + app['name'].strip()
                if len(message) > MAX_ANSWER_CHARS:
                    message = message[:MAX_ANSWER_CHARS - 1].rstrip() + '…'
                return reply('reply', message)
    return reply('clarify', '暂时读不到电脑的当前状态，请确认 Mac 已连接并重试。')


def action_plan(command, apps, context):
    candidate = planner.local_plan(command, apps, context)
    if candidate and candidate['decision'] == 'execute' and all(
        step['op'] in planner.MODEL_OPS for step in candidate['steps']
    ):
        return candidate
    if re.match(r'^(?:打开|切换到|关闭|退出|隐藏)', command):
        return reply('clarify', '请说出要操作的应用或常用文件夹名称。')
    return reply('clarify', '这项操作暂未支持。可以试“帮我打开下载文件夹”。')


def _short_answer(value):
    if not isinstance(value, dict) or set(value) != {'points'} or not isinstance(value['points'], list):
        raise ValueError('问答格式不正确')
    points = []
    for point in value['points'][:MAX_ANSWER_POINTS]:
        if not isinstance(point, str):
            raise ValueError('问答要点必须是文字')
        point = ' '.join(point.split())
        if point:
            points.append(point)
    if not points:
        raise ValueError('模型没有给出回答')

    message = '\n'.join(points)
    if len(message) <= MAX_ANSWER_CHARS:
        return message

    # Keep one complete sentence for each point if they fit together.
    sentences = [re.match(r'.*?[。！？!?]', point) for point in points]
    shorter = '\n'.join(sentence.group() if sentence else point for sentence, point in zip(sentences, points))
    if len(shorter) <= MAX_ANSWER_CHARS:
        return shorter
    raise AnswerTooLong


async def answer(question, config):
    ai = config.get('ai', {})
    if not ai.get('apiKey', '').strip():
        return reply('clarify', '普通问答需要模型服务，请在 Mac 的「模型与语音」中填写模型 Key。')
    try:
        response = await planner.model_json(ai, ANSWER_INSTRUCTION, question, max_tokens=320)
        return reply('reply', _short_answer(response), source='model')
    except AnswerTooLong:
        return reply('clarify', '这次答复太长，请先问其中一个具体问题。')
    except planner.ModelRequestError as error:
        return reply('clarify', str(error))
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError):
        return reply('clarify', '这次没有收到可用的答案，请把问题说短一点再试。')
