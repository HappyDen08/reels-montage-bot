import json
import sys
import uuid

TG = {"telegramApi": {"id": "reelsTelegram0001", "name": "Telegram local"}}
PG = {"postgres": {"id": "reelsPostgres0001", "name": "Reels Postgres"}}
AN = {"anthropicApi": {"id": "reelsAnthropic001", "name": "Anthropic"}}
R = "http://renderer:8000"
P = "$('Parse').first().json"
ESC = ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')"
KINDS = ["file", "go", "clear", "videos", "tpl", "r", "a", "x", "s", "d", "n", "prompt", "p", "setprompt", "ignore",
         "ready", "brief", "start", "video", "post", "menu", "postgo", "f", "m", "u", "music", "e", "change",
         "montage", "own", "owngo"]
READY_BUTTON = "Матеріал готовий"
GO_BUTTON = "Монтувати"
VIDEO_BUTTON = "Викласти відео"
POST_BUTTON = "Викласти пост"
BACK_BUTTON = "Назад"
POST_GO_BUTTON = "Підготувати пост"
MONTAGE_BUTTON = "Змонтувати"
OWN_VIDEO_BUTTON = "Готове відео"
OWN_GO_BUTTON = "Підготувати Reel"
# the bot keeps no state: a reply to the message starting with one of these texts is the new instructions
PROMPT_REQUEST = "Відповідай на це повідомлення своїми інструкціями для підписів і хештегів"
MONTAGE_REQUEST = "Відповідай на це повідомлення своїми інструкціями для монтажу"
POST_PROMPT_REQUEST = "Відповідай на це повідомлення своїми інструкціями для підписів постів і хештегів"
# followed by the job id: a reply to this message searches music for that Reel
MUSIC_REQUEST = "Музика для Reel"
# followed by the job id: a reply to this message re-renders that Reel with the changes it asks for
CHANGE_REQUEST = "Правки для Reel"
# the start of a caption the model could not write; such a caption must never be published
CAPTION_UNAVAILABLE = "Підпис недоступний"
# the marker before the bot spoke Ukrainian: captions saved with it must not be published either
OLD_CAPTION_UNAVAILABLE = "Caption unavailable"
MAX_INSTRUCTIONS = 1500

nodes, connections = [], {}


def node(name, type_, version, params, pos, creds=None, **extra):
    n = {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "reels/" + name)),
        "name": name,
        "type": "n8n-nodes-base." + type_,
        "typeVersion": version,
        "position": pos,
        "parameters": params,
    }
    if creds:
        n["credentials"] = creds
    n.update(extra)
    nodes.append(n)
    return name


def link(src, dst, output=0):
    outs = connections.setdefault(src, {"main": []})["main"]
    while len(outs) <= output:
        outs.append([])
    outs[output].append({"node": dst, "type": "main", "index": 0})


def http(name, method, url, pos, body=None, timeout=None, **extra):
    params = {"method": method, "url": "=" + url, "options": {}}
    if body:
        params.update(sendBody=True, specifyBody="json", jsonBody="={{ JSON.stringify(" + body + ") }}")
    if timeout:
        params["options"]["timeout"] = timeout
    return node(name, "httpRequest", 4.2, params, pos, **extra)


def pg(name, query, values, pos):
    params = {"operation": "executeQuery", "query": query, "options": {"queryReplacement": "={{ " + values + " }}"}}
    return node(name, "postgres", 2.6, params, pos, PG)


def switch(name, expr, outputs, pos):
    return node(name, "switch", 3.2, {"mode": "expression", "numberOutputs": outputs, "output": "={{ " + expr + " }}"}, pos)


def send(name, text, pos, keyboard=None, html=False, keys="reel"):
    """keys: which buttons to set under the text field; None leaves the current ones, for messages of any flow."""
    if not keyboard and keys:
        # a message in a flow re-sends its buttons: a force-reply prompt hides them in Telegram clients
        return send_keyboard(name, text, pos, html, keys)
    params = {
        "operation": "sendMessage",
        "chatId": "={{ " + P + ".chat_id }}",
        "text": "={{ " + text + " }}",
        "additionalFields": {"appendAttribution": False},
    }
    if html:
        params["additionalFields"]["parse_mode"] = "HTML"
    if keyboard:
        params.update(replyMarkup="inlineKeyboard", inlineKeyboard=keyboard)
    return node(name, "telegram", 1.2, params, pos, TG)


def edit(name, text, pos, keyboard=None):
    params = {
        "operation": "editMessageText",
        "chatId": "={{ " + P + ".chat_id }}",
        "messageId": "={{ " + P + ".message_id }}",
        "text": "={{ " + text + " }}",
        "additionalFields": {},
    }
    if keyboard:
        params.update(replyMarkup="inlineKeyboard", inlineKeyboard=keyboard)
    return node(name, "telegram", 1.2, params, pos, TG)


def send_video(name, job_id, pos, caption=None):
    """Sends a fresh copy of the video; links into the send go to the returned node, which makes that copy."""
    copy = name + " Copy"
    http(copy, "POST", R + "/outputs/{{ " + job_id + " }}/copies", [pos[0] - 110, pos[1] + 80])
    params = {
        "operation": "sendVideo",
        "chatId": "={{ " + P + ".chat_id }}",
        "file": "=file://{{ $('" + copy + "').first().json.path }}",
        "additionalFields": {"caption": "={{ " + caption + " }}"} if caption else {},
    }
    node(name, "telegram", 1.2, params, pos, TG)
    link(copy, name)
    return copy


def button(text, data):
    return "{ text: " + text + ", callback_data: " + data + " }"


def send_list(name, text, items, row, pos):
    body = (
        "{ chat_id: " + P + ".chat_id, text: " + text + ", "
        "reply_markup: { inline_keyboard: " + items + ".map(" + row + ") } }"
    )
    return http(name, "POST", "http://tg-proxy:8080/sendMessage", pos, body=body)


def send_keyboard(name, text, pos, html=False, keys="reel"):
    """A message that also sets the buttons under the chat's text field: the main menu, a Reel's or a post's."""
    rows = {
        "menu": [[VIDEO_BUTTON, POST_BUTTON]],
        "video": [[MONTAGE_BUTTON, OWN_VIDEO_BUTTON], [BACK_BUTTON]],
        "own": [[OWN_GO_BUTTON], [BACK_BUTTON]],
        "reel": [[READY_BUTTON, GO_BUTTON], [BACK_BUTTON]],
        "post": [[POST_GO_BUTTON], [BACK_BUTTON]],
    }[keys]
    keyboard = "[" + ", ".join("[" + ", ".join("{ text: '" + b + "' }" for b in row) + "]" for row in rows) + "]"
    body = (
        "{ chat_id: " + P + ".chat_id, text: " + text + ", " + ("parse_mode: 'HTML', " if html else "")
        + "reply_markup: { keyboard: " + keyboard + ", resize_keyboard: true, is_persistent: true } }"
    )
    return http(name, "POST", "http://tg-proxy:8080/sendMessage", pos, body=body)


def proxy(name, method, body, pos, **extra):
    """A Bot API call through tg-proxy, for what n8n's Telegram node cannot send: dynamic keyboards, albums."""
    return http(name, "POST", "http://tg-proxy:8080/" + method, pos, body=body, **extra)


FIT_LABELS = "({ crop: 'Обрізати', white: 'Білі поля', blur: 'Розмитий фон' })"


def post_keyboard(job_id, items, message_ids):
    """Buttons under a post's caption: how to fit each photo that needs it, then the decision.
    A fit button names the photo's message, so the photo is replaced in place."""
    job = "String(" + job_id + ")"
    return (
        "{ inline_keyboard: [...(" + items + ").filter((i) => i.choices).map((i) => ['crop', 'white', 'blur'].map((f) => "
        "({ text: (i.fit === f ? '• ' : '') + i.n + ': ' + " + FIT_LABELS + "[f], "
        "callback_data: 'f:' + " + job + " + '-' + i.n + '-' + f + '-' + (" + message_ids + ")[i.n - 1] }))), "
        "[{ text: 'Опублікувати', callback_data: 'a:' + " + job + " }, { text: 'Відхилити', callback_data: 'x:' + " + job + " }], "
        "[{ text: 'Новий підпис', callback_data: 'r:' + " + job + " }]] }"
    )


def static_row(*buttons):
    return {"row": {"buttons": [{"text": t, "additionalFields": {"callback_data": d}} for t, d in buttons]}}


PARSE = r"""
const u = $json;
const out = { kind: 'ignore' };
if (u.callback_query) {
  const q = u.callback_query;
  const m = /^(tpl|a|r|x|s|d|n|p|f|m|u|e):([a-z0-9_-]{1,40})$/.exec(q.data ?? '');
  out.query_id = q.id;
  out.chat_id = q.message?.chat?.id;
  out.message_id = q.message?.message_id;
  // a post's buttons carry the message ids of its photos, so a fit or a new caption keeps them
  out.markup = q.message?.reply_markup;
  out.query_data = q.data;
  const argOk = m && (m[1] === 'tpl'
    || (m[1] === 'p' ? ['cedit', 'cclear', 'medit', 'mclear', 'pedit', 'pclear'].includes(m[2])
      : m[1] === 'f' ? /^\d{1,15}-\d{1,2}-(crop|white|blur)-\d{1,15}$/.test(m[2])
      : m[1] === 'u' ? /^\d{1,15}-\d{1,20}$/.test(m[2])
      : /^\d{1,15}$/.test(m[2])));
  if (argOk && out.chat_id) {
    out.kind = m[1];
    out.arg = m[2];
  }
} else if (u.message) {
  const msg = u.message;
  out.chat_id = msg.chat.id;
  out.message_id = msg.message_id;
  const text = (msg.text ?? '').trim();
  const command = {
    '/go': 'go', '/clear': 'clear', '/videos': 'videos', '/prompt': 'prompt', '/ready': 'ready', '/start': 'start',
    '__READY_BUTTON__': 'ready', '__GO_BUTTON__': 'go',
    '__VIDEO_BUTTON__': 'video', '__POST_BUTTON__': 'post', '__BACK_BUTTON__': 'menu', '__POST_GO_BUTTON__': 'postgo',
    '__MONTAGE_BUTTON__': 'montage', '__OWN_VIDEO_BUTTON__': 'own', '__OWN_GO_BUTTON__': 'owngo',
  }[text.split('@')[0]];
  const replyTo = msg.reply_to_message;
  const requested = !replyTo?.from?.is_bot ? null
    : (replyTo.text ?? '').startsWith('__PROMPT_REQUEST__') ? 'caption_instructions'
    : (replyTo.text ?? '').startsWith('__MONTAGE_REQUEST__') ? 'montage_instructions'
    : (replyTo.text ?? '').startsWith('__POST_PROMPT_REQUEST__') ? 'post_caption_instructions' : null;
  const isInstructions = requested && msg.text;
  const musicFor = replyTo?.from?.is_bot ? /^__MUSIC_REQUEST__ (\d{1,15})\./.exec(replyTo.text ?? '') : null;
  const changeFor = replyTo?.from?.is_bot ? /^__CHANGE_REQUEST__ (\d{1,15})\./.exec(replyTo.text ?? '') : null;
  const doc = msg.document;
  let file;
  if (msg.photo) file = { id: msg.photo.at(-1).file_id, ext: 'jpg' };
  else if (msg.video) file = { id: msg.video.file_id, name: msg.video.file_name, mime: msg.video.mime_type ?? 'video/mp4' };
  else if (doc && /^(image|video)\//.test(doc.mime_type ?? '')) file = { id: doc.file_id, name: doc.file_name, mime: doc.mime_type };
  if (command) {
    out.kind = command;
    // the montage is always made by the model; the other templates stay on the server, out of the bot
    if (command === 'go') out.arg = 'ai';
    if (command === 'postgo') out.arg = 'post';
    if (command === 'owngo') out.arg = 'own';
  } else if (isInstructions) {
    out.kind = 'setprompt';
    out.key = requested;
    out.text = text;
  } else if (changeFor && text) {
    out.kind = 'change';
    out.arg = changeFor[1];
    out.text = text;
  } else if (musicFor && text) {
    out.kind = 'music';
    out.arg = musicFor[1];
    out.text = text.slice(0, 100);
  } else if (text && !text.startsWith('/')) {
    out.kind = 'brief';
    out.text = text;
  } else if (file) {
    const fromName = /\.([A-Za-z0-9]{1,5})$/.exec(file.name ?? '')?.[1];
    const ext = (file.ext ?? fromName ?? file.mime.split('/')[1]).toLowerCase();
    out.kind = 'file';
    out.file_id = file.id;
    out.ext = ext === 'quicktime' ? 'mov' : ext;
    const trim = (file.mime ?? '').startsWith('video/')
      ? /^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*$/.exec(msg.caption ?? '')
      : null;
    if (trim && Number(trim[2]) > Number(trim[1])) {
      out.start = Number(trim[1]);
      out.end = Number(trim[2]);
    } else if ((file.mime ?? '').startsWith('video/') && (msg.caption ?? '').trim()) {
      out.brief = msg.caption.trim();
    }
  }
}
return { json: out };
""".strip().replace("__PROMPT_REQUEST__", PROMPT_REQUEST).replace("__MONTAGE_REQUEST__", MONTAGE_REQUEST) \
    .replace("__READY_BUTTON__", READY_BUTTON).replace("__GO_BUTTON__", GO_BUTTON) \
    .replace("__VIDEO_BUTTON__", VIDEO_BUTTON).replace("__POST_BUTTON__", POST_BUTTON) \
    .replace("__BACK_BUTTON__", BACK_BUTTON).replace("__POST_GO_BUTTON__", POST_GO_BUTTON) \
    .replace("__POST_PROMPT_REQUEST__", POST_PROMPT_REQUEST).replace("__MUSIC_REQUEST__", MUSIC_REQUEST) \
    .replace("__CHANGE_REQUEST__", CHANGE_REQUEST).replace("__MONTAGE_BUTTON__", MONTAGE_BUTTON) \
    .replace("__OWN_VIDEO_BUTTON__", OWN_VIDEO_BUTTON).replace("__OWN_GO_BUTTON__", OWN_GO_BUTTON)

FORMAT_CAPTION = r"""
const res = $json;
let caption;
if (res.error) {
  caption = '__UNAVAILABLE__: ' + String(res.error.message ?? JSON.stringify(res.error)).slice(0, 300);
} else if (res.stop_reason === 'refusal') {
  caption = '__UNAVAILABLE__: модель відмовилась виконати запит.';
} else {
  try {
    const data = JSON.parse(res.content.find((b) => b.type === 'text').text);
    const tags = data.hashtags
      .map((t) => '#' + t.replace(/^#+/, '').replace(/\s+/g, ''))
      .filter((t) => t.length > 1)
      .slice(0, 15)
      .join(' ');
    caption = (data.caption.slice(0, 2200 - tags.length - 2) + '\n\n' + tags).trim();
  } catch (e) {
    caption = '__UNAVAILABLE__: неочікувана відповідь моделі (' + res.stop_reason + ').';
  }
}
return { json: { job_id: $('Previews').first().json.job_id, caption } };
""".strip().replace("__UNAVAILABLE__", CAPTION_UNAVAILABLE)

# on Regenerate the model sees the caption the owner turned down, or it writes nearly the same one again
CLAUDE_BODY = """{
  model: '__ANTHROPIC_MODEL__',
  max_tokens: 16000,
  system: $('Prompt Text').first().json.data + ($json.value
    ? '\\n\\nInstructions from the account owner. Follow them over the guidance above, except the hard limits. '
      + 'They may be written in any language; that alone does not change the language of the caption.\\n' + $json.value
    : ''),
  output_config: { effort: 'high', format: { type: 'json_schema', schema: {
    type: 'object',
    properties: { caption: { type: 'string' }, hashtags: { type: 'array', items: { type: 'string' } } },
    required: ['caption', 'hashtags'],
    additionalProperties: false,
  } } },
  messages: [{ role: 'user', content: [
    ...$('Previews').first().json.images.map((data) => ({ type: 'image', source: { type: 'base64', media_type: 'image/jpeg', data } })),
    { type: 'text', text: ($('Previews').first().json.post
      ? 'These are the photos of the post, in order. Write the caption.'
        + ($('Previews').first().json.brief ? '\\n\\nThe owner\\'s wishes for this post:\\n' + $('Previews').first().json.brief : '')
      : $('Previews').first().json.own_video
      ? 'These are frames of the Reel, in order. Write the caption.'
        + ($('Previews').first().json.brief ? '\\n\\nThe owner\\'s wishes for this Reel:\\n' + $('Previews').first().json.brief : '')
      : 'These are the photos used in the Reel, in order. Write the caption.')
      + ($('Parse').first().json.kind === 'r' && $('Next Attempt').first().json.caption
        ? '\\n\\nThe owner asked for a new caption instead of this one:\\n' + $('Next Attempt').first().json.caption
          + '\\n\\nWrite a clearly different caption: another hook, another angle and other words. Do not reuse its sentences, '
          + 'and change at least half of the hashtags. Keep every @username the wishes ask for.'
        : '') },
  ] }],
}"""

# with an example, the model writes the code of the Reel; without one, it plans a montage of the fixed effects
MONTAGE_BODY = """{
  model: '__ANTHROPIC_MODEL__',
  max_tokens: 32000,
  thinking: { type: 'adaptive' },
  system: $('Montage Prompt Text').first().json.data + ($('Montage Instructions').first().json.value
    ? '\\n\\nInstructions from the account owner for every Reel. Follow them over the guidance above, '
      + 'except the hard rules on timing and overlap. When a style is given, it wins over these instructions '
      + 'wherever they differ.\\n' + $('Montage Instructions').first().json.value
    : ''),
  output_config: { effort: 'high', format: { type: 'json_schema', schema: $('Beats').first().json.style ? {
    type: 'object',
    properties: { idea: { type: 'string' }, code: { type: 'string' } },
    required: ['idea', 'code'],
    additionalProperties: false,
  } : {
    type: 'object',
    properties: {
      idea: { type: 'string' },
      first: { type: 'object', properties: __TAKE__, required: __TAKE_KEYS__, additionalProperties: false },
      switches: { type: 'array', items: {
        type: 'object',
        properties: {
          time: { type: 'number' },
          base: { type: 'string', enum: ['none', 'cut', 'fade', 'slide', 'wipe', 'reveal', 'flash', 'blur', 'zoom', 'circle', 'whip', 'flip', 'split', 'slider', 'dip', 'spin'] },
          overlays: { type: 'array', items: { type: 'string', enum: ['leak', 'glitch', 'punch', 'shake', 'flash', 'rgb'] } },
          seconds: { type: 'number' },
          direction: { type: 'string', enum: ['left', 'right', 'up', 'down'] },
          ...__TAKE__,
        },
        required: ['time', 'base', 'overlays', 'seconds', 'direction', ...__TAKE_KEYS__],
        additionalProperties: false,
      } },
      texts: { type: 'array', items: {
        type: 'object',
        properties: {
          text: { type: 'string' }, start: { type: 'number' }, end: { type: 'number' },
          position: { type: 'string', enum: ['top', 'middle', 'bottom'] },
          size: { type: 'string', enum: ['small', 'medium', 'large'] },
        },
        required: ['text', 'start', 'end', 'position', 'size'],
        additionalProperties: false,
      } },
    },
    required: ['idea', 'first', 'switches', 'texts'],
    additionalProperties: false,
  } } },
  messages: [{ role: 'user', content: [
    ...$('Montage Previews').first().json.items.flatMap((it) => [
      { type: 'text', text: it.kind === 'photo' ? 'Item ' + it.item + ': photo'
        : 'Item ' + it.item + ': clip, ' + it.seconds + ' s; frames ' + (1 / it.sheet_fps).toFixed(2)
          + ' s apart, left to right, then top to bottom, from its start' },
      { type: 'image', source: { type: 'base64', media_type: 'image/jpeg', data: it.image } },
    ]),
    ...($('Montage Previews').first().json.example.length ? [
      { type: 'text', text: 'Frame sheets of the example; its hard cuts at (seconds): '
        + ($('Montage Previews').first().json.cuts.join(', ') || 'none found') },
      ...$('Montage Previews').first().json.example.map((data) => ({ type: 'image', source: { type: 'base64', media_type: 'image/jpeg', data } })),
    ] : []),
    { type: 'text', text: 'Sound analysis:\\n' + JSON.stringify($('Beats').first().json) },
    ...($('Beats').first().json.previous && !$('Beats').first().json.style && $('Parse').first().json.kind !== 'change'
      ? [{ type: 'text', text: 'Direction for this variant: ' + __DIRECTIONS__[$('Beats').first().json.previous.idea.length % __DIRECTION_COUNT__] }]
      : []),
    ...($('Parse').first().json.kind === 'change'
      ? [{ type: 'text', text: 'Changes the owner asks for after watching the montage in previous:\\n' + $('Parse').first().json.text }]
      : []),
    __FIX__
  ] }],
}""".replace("__TAKE_KEYS__", "['item', 'clip_start', 'speed', 'fit', 'look', 'frame']").replace("__TAKE__", """{
        item: { type: 'integer' },
        clip_start: { type: 'number' },
        speed: { type: 'number' },
        fit: { type: 'string', enum: ['fill', 'fit'] },
        look: { type: 'string', enum: ['none', 'bw', 'contrast', 'warm', 'cool', 'faded'] },
        frame: {
          type: 'object',
          properties: {
            ...__VIEW__,
            to: { type: 'object', properties: __VIEW__, required: __VIEW_KEYS__, additionalProperties: false },
          },
          required: [...__VIEW_KEYS__, 'to'],
          additionalProperties: false,
        },
      }""").replace("__VIEW_KEYS__", "['zoom', 'x', 'y', 'angle']").replace(
    "__VIEW__", "{ zoom: { type: 'number' }, x: { type: 'number' }, y: { type: 'number' }, angle: { type: 'number' } }")
# a variant without a reference gets one of these ways to tell the story, or the model only shifts the previous
# montage by a beat; with a reference, its structure stays and the variant changes only the details;
# picked from the previous idea, so the fix of a rejected montage keeps the same direction
VARIANT_DIRECTIONS = [
    "open on the finished result, show the original in quick contrasts, and land on the result again.",
    "calm and cinematic: slow moves, soft fades and reveals, a switch every 4 beats, one strong reveal near the end.",
    "fast and punchy: a switch on almost every beat, with whip, zoom and glitch or punch on the strongest beats.",
    "details first: close-ups only until the last third, then the whole picture revealed with a slider.",
    "side by side: build around split and slider comparisons of the original and the result.",
]
MONTAGE_BODY = MONTAGE_BODY.replace("__DIRECTIONS__", json.dumps(VARIANT_DIRECTIONS)).replace(
    "__DIRECTION_COUNT__", str(len(VARIANT_DIRECTIONS)))
STYLE_BODY = """{
  model: '__ANTHROPIC_MODEL__',
  max_tokens: 16000,
  thinking: { type: 'adaptive' },
  system: $json.data,
  output_config: { effort: 'high', format: { type: 'json_schema', schema: {
    type: 'object',
    properties: {
      idea: { type: 'string' },
      layout: { type: 'string' },
      pacing: { type: 'string' },
      transitions: { type: 'array', items: {
        type: 'object',
        properties: { time: { type: 'number' }, looks_like: { type: 'string' } },
        required: ['time', 'looks_like'],
        additionalProperties: false,
      } },
      not_reproducible: { type: 'string' },
    },
    required: ['idea', 'layout', 'pacing', 'transitions', 'not_reproducible'],
    additionalProperties: false,
  } } },
  messages: [{ role: 'user', content: [
    { type: 'text', text: 'Frame sheets of the reference Reel:' },
    ...$('Style').first().json.sheets.map((data) => ({ type: 'image', source: { type: 'base64', media_type: 'image/jpeg', data } })),
    { type: 'text', text: 'Hard cuts at (seconds): ' + ($('Style').first().json.cuts.join(', ') || 'none found')
      + '\\nOwner\\'s brief: ' + ($('Style').first().json.brief ?? 'none') },
  ] }],
}"""
MONTAGE_TEXT = "$('Claude Montage').first().json.content.find((b) => b.type === 'text').text"
FIX_TEXT = (
    "{ type: 'text', text: 'Your montage was ' + " + MONTAGE_TEXT + " + "
    "' and the renderer rejected it: ' + JSON.stringify($json.error).slice(0, 1000) + "
    "'. Return a corrected montage.' },"
)

ALLOWED = (
    "'__ALLOWED_TG_USER_IDS__'.split(',').includes("
    "String($json.message?.from?.id ?? $json.callback_query?.from?.id))"
)

# --- entry
node("Telegram Trigger", "telegramTrigger", 1.5,
     {"updates": ["message", "callback_query"], "additionalFields": {"userIds": "__ALLOWED_TG_USER_IDS__"}},
     [0, 600], TG, webhookId="2f6f5b0e-8c1d-4e0a-9a53-7d1c6b1e4a10")
node("Allowed", "if", 2.2, {
    "conditions": {
        "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
        "conditions": [{
            "id": "6b1f0a52-2f0e-4c57-9d0b-3a8f5d2c7e11",
            "leftValue": "={{ " + ALLOWED + " }}",
            "rightValue": "",
            "operator": {"type": "boolean", "operation": "true", "singleValue": True},
        }],
        "combinator": "and",
    },
    "options": {},
}, [220, 600])
node("Parse", "code", 2, {"mode": "runOnceForEachItem", "jsCode": PARSE}, [440, 600])
switch("Route", str(KINDS) + ".indexOf($json.kind)", len(KINDS), [660, 600])
link("Telegram Trigger", "Allowed")
link("Allowed", "Parse")
link("Parse", "Route")

node("Answer Callback", "telegram", 1.2, {
    "resource": "callback",
    "operation": "answerQuery",
    "queryId": "={{ $json.query_id }}",
    "additionalFields": {"text": "={{ ['tpl', 'n'].includes($json.kind) ? 'Монтую...' : '' }}"},
}, [900, 1500], TG, onError="continueRegularOutput")
for kind in ("tpl", "r", "a", "x", "s", "d", "n", "p", "f", "m", "u", "e"):
    link("Route", "Answer Callback", KINDS.index(kind))

# --- incoming file
node("Get File", "telegram", 1.2, {"resource": "file", "operation": "get", "fileId": "={{ $json.file_id }}", "download": False}, [900, 0], TG)
http("Save To Inbox", "POST", R + "/inbox/{{ " + P + ".chat_id }}/files", [1120, 0],
     body="{ message_id: " + P + ".message_id, src: $json.result.file_path, ext: " + P + ".ext, "
          "start: " + P + ".start ?? null, end: " + P + ".end ?? null, brief: " + P + ".brief ?? null }",
     onError="continueErrorOutput")
SOUND_START = "$('Beats').first().json.sound_start"
SOUND_HINT = (
    "$('Beats').isExecuted ? 'Звук з ' + Math.floor(" + SOUND_START + " / 60) + ':' + String(Math.floor("
    + SOUND_START + " % 60)).padStart(2, '0') + ' твого відео з музикою.' : ''"
)
send("Send Not Accepted",
     # n8n puts its generic text for a status (422: "Your request is invalid...") in message, the renderer's reason in description
     "('Файл не прийнято: ' + String($json.error?.description || $json.error?.message || $json.error || 'невідома помилка').slice(0, 300))" + ESC,
     [1340, 0], html=True, keys=None)
switch("Is Material", "$json.role === 'material' && !$json.late ? 0 : 1", 2, [1340, -160])
send("Send Role",
     "$json.late ? 'Додано до матеріалу, усього файлів: ' + $json.count + '.' "
     ": $json.role === 'sound' "
     "? 'Музика: ' + $json.seconds + ' с. Далі за бажанням: приклад Reel, з якого брати ідеї, і текст із "
     "побажаннями (що написати на відео і де). Потім натисни " + GO_BUTTON + ".' "
     ": 'Приклад: ' + $json.seconds + ' с. Далі за бажанням: текст із побажаннями. Потім натисни " + GO_BUTTON + ".'",
     [1560, -160])
link("Route", "Get File", KINDS.index("file"))
link("Get File", "Save To Inbox")
link("Save To Inbox", "Is Material", 0)
link("Is Material", "Send Role", 1)
link("Save To Inbox", "Send Not Accepted", 1)

# --- Матеріал готовий: the material is complete, the next videos are the music and an example
http("Material Ready", "POST", R + "/inbox/{{ $json.chat_id }}/ready", [900, -320],
     body="{ message_id: $json.message_id }", onError="continueErrorOutput")
send_keyboard("Send Ready",
              "'Матеріал: ' + $json.photos + ' фото, ' + $json.clips + ' відео. Тепер надішли відео з музикою; "
              "потім за бажанням приклад Reel і текст із побажаннями. Потім натисни " + GO_BUTTON + ".'",
              [1120, -320])
send("Send Not Ready",
     "String($json.error?.message ?? $json.error ?? 'невідома помилка').slice(0, 300)" + ESC, [1120, -480], html=True,
     keys=None)
link("Route", "Material Ready", KINDS.index("ready"))
link("Material Ready", "Send Ready", 0)
link("Material Ready", "Send Not Ready", 1)

# --- any other text: wishes for this Reel or post: what to write on the video, who to tag in the caption
http("Save Brief", "POST", R + "/inbox/{{ $json.chat_id }}/brief", [900, -640],
     body="{ text: $json.text }", onError="continueErrorOutput")
send("Send Brief Saved", "'Текст збережено: монтаж або підпис поста його врахує.'", [1120, -640], keys=None)
link("Route", "Save Brief", KINDS.index("brief"))
link("Save Brief", "Send Brief Saved", 0)
link("Save Brief", "Send Not Ready", 1)

# --- /start and Назад: the main menu; Викласти відео: the Reel's buttons; Викласти пост: not made yet
send_keyboard("Send Menu", "'Обери, що зробити.'", [900, -960], keys="menu")
link("Route", "Send Menu", KINDS.index("start"))
link("Route", "Send Menu", KINDS.index("menu"))
send_keyboard("Send Help",
              "'Надішли фото й відео для Reel, потім натисни " + READY_BUTTON + ". Після цього: відео з музикою, "
              "за бажанням приклад Reel і текст із побажаннями, потім " + GO_BUTTON + ".'",
              [900, -800])
link("Route", "Send Help", KINDS.index("montage"))
send_keyboard("Send Video Menu", "'Змонтувати Reel з фото й відео чи викласти готове відео?'", [900, -880], keys="video")
link("Route", "Send Video Menu", KINDS.index("video"))
send_keyboard("Send Own Help",
              "'Надішли готове відео, краще файлом, щоб Telegram його не стискав. За бажанням текст для підпису: "
              "кого позначити (@username) і що сказати. Потім натисни " + OWN_GO_BUTTON + ".'", [900, -1440], keys="own")
link("Route", "Send Own Help", KINDS.index("own"))
send_keyboard("Send Post Help",
              "'Надішли фото для поста файлами, щоб зберегти повну якість: одне фото — пост, кілька (до 10) — "
              "карусель. Потім за бажанням текст: кого позначити (@username) і що сказати. Потім натисни "
              + POST_GO_BUTTON + ".'", [900, -1120], keys="post")
link("Route", "Send Post Help", KINDS.index("post"))

# --- Підготувати пост: a new post job when the inbox holds only photos
http("Post Inbox", "GET", R + "/inbox/{{ $json.chat_id }}", [900, -1280])
switch("Can Post", "$json.post_problem ? 0 : 1", 2, [1010, -1280])
send("Send Cannot Post", "'Не вдається зробити пост: ' + $json.post_problem + '.'", [1120, -1360], keys=None)
send("Send Preparing", "'Готую пост.'", [1120, -1200], keys=None)
link("Route", "Post Inbox", KINDS.index("postgo"))
link("Post Inbox", "Can Post")
link("Can Post", "Send Cannot Post", 0)
link("Can Post", "Send Preparing", 1)
link("Can Post", "Create Job", 1)

# --- Підготувати Reel: a new job for a finished video, published as it is
http("Own Inbox", "GET", R + "/inbox/{{ $json.chat_id }}", [900, -1600])
switch("Can Own", "$json.own_video_problem ? 0 : 1", 2, [1010, -1600])
send("Send Cannot Own", "'Не вдається підготувати Reel: ' + $json.own_video_problem + '.'", [1120, -1680], keys=None)
send("Send Preparing Own", "'Готую Reel.'", [1120, -1520], keys=None)
link("Route", "Own Inbox", KINDS.index("owngo"))
link("Own Inbox", "Can Own")
link("Can Own", "Send Cannot Own", 0)
link("Can Own", "Send Preparing Own", 1)
link("Can Own", "Create Job", 1)

# --- Монтувати: a new job with the model's montage, when the inbox has what it needs
http("Inbox Count", "GET", R + "/inbox/{{ $json.chat_id }}", [900, 160])
switch("Can Montage", "$json.templates.includes('ai') ? 1 : 0", 2, [1010, 160])
send("Send Cannot Montage",
     "!$json.count ? 'Файлів ще немає. Спершу надішли фото або відео.' : 'Для монтажу потрібно від 1 до 12 фото "
     "або відео, потім " + READY_BUTTON + " і відео з музикою. Файлів зараз: ' + $json.count + '.'", [1120, 80])
send("Send Montaging", "'Монтую. Писатиму про кожен довгий крок, а якщо щось зламається, напишу помилку.'", [1120, 240])
link("Route", "Inbox Count", KINDS.index("go"))
link("Inbox Count", "Can Montage")
link("Can Montage", "Send Cannot Montage", 0)
link("Can Montage", "Send Montaging", 1)
link("Can Montage", "Create Job", 1)

# --- /clear
http("Clear Inbox", "DELETE", R + "/inbox/{{ $json.chat_id }}", [900, 320])
send_keyboard("Send Cleared", "'Очищено. Надсилай матеріал для наступного Reel.'", [1120, 320])
link("Route", "Clear Inbox", KINDS.index("clear"))
link("Clear Inbox", "Send Cleared")

# --- /videos, s:<job_id>, d:<job_id>
http("List Outputs", "GET", R + "/outputs", [900, 480])
send_list("Send Videos", "$json.outputs.length ? 'Відео на сервері:' : 'На сервері немає відео.'",
          "$json.outputs",
          "(o) => [" + button("'Надіслати ' + o.job_id + ' (' + o.size_mb + ' МБ)'", "'s:' + o.job_id") + ", "
          + button("'Видалити ' + o.job_id", "'d:' + o.job_id") + "]", [1120, 480])
link("Route", "List Outputs", KINDS.index("videos"))
link("List Outputs", "Send Videos")

link("Route", send_video("Send Stored Video", P + ".arg", [900, 1660]), KINDS.index("s"))
http("Delete Output", "DELETE", R + "/outputs/{{ $json.arg }}", [900, 1820])
send("Send Deleted", "'Відео ' + " + P + ".arg + ' видалено.'", [1120, 1820])
link("Route", "Delete Output", KINDS.index("d"))
link("Delete Output", "Send Deleted")

# --- tpl:<name>
pg("Create Job",
   "INSERT INTO reels.jobs (chat_id, template, status, attempts) VALUES ($1, $2, 'rendering', 1) RETURNING id",
   "[" + P + ".chat_id, " + P + ".arg]", [900, 700])
http("Move Files", "POST", R + "/jobs", [1120, 700],
     body="{ job_id: $json.id, chat_id: " + P + ".chat_id }", onError="continueErrorOutput")
switch("Is AI", "({ ai: 1, post: 2, own: 3 })[" + P + ".arg] ?? 0", 4, [1230, 700])
http("Prepare Post", "POST", R + "/posts/{{ $json.job_id }}/prepare", [1340, 540], onError="continueErrorOutput")
http("Prepare Own", "POST", R + "/reels/{{ $json.job_id }}/prepare", [1340, 380], onError="continueErrorOutput")
http("Render", "POST", R + "/render", [1340, 700],
     body="{ job_id: $json.job_id, template: " + P + ".arg }", timeout=1800000, onError="continueErrorOutput")
# a failed variant keeps its job pending, so only a new job is marked failed
pg("Mark Failed", "UPDATE reels.jobs SET status = 'failed' WHERE id = $1",
   "[['tpl', 'go', 'postgo', 'owngo'].includes(" + P + ".kind) ? $('Create Job').first().json.id : 0]", [1560, 900])
send("Send Failed",
     "('Помилка на кроці ' + $prevNode.name + ': ' + String($json.error?.message ?? $json.error ?? 'невідома помилка').slice(0, 500))" + ESC,
     [1560, 1060], html=True, keys=None)
link("Route", "Create Job", KINDS.index("tpl"))
link("Create Job", "Move Files")
link("Move Files", "Is AI")
link("Is AI", "Render", 0)
link("Is AI", "Prepare Post", 2)
link("Prepare Post", "Previews", 0)
link("Is AI", "Prepare Own", 3)
link("Prepare Own", "Previews", 0)
for failing in ("Move Files", "Render", "Prepare Post", "Prepare Own"):
    link(failing, "Send Failed", 1)
    link(failing, "Mark Failed", 1)

# --- r:<job_id>
pg("Next Attempt",
   "UPDATE reels.jobs SET attempts = attempts + 1 WHERE id = $1 AND chat_id = $2 AND status = 'pending' "
   "RETURNING id AS job_id, caption",
   "[$json.arg, $json.chat_id]", [900, 1180])
switch("Has Job", "$json.job_id ? 0 : 1", 2, [1120, 1180])
link("Route", "Next Attempt", KINDS.index("r"))
link("Next Attempt", "Has Job")
link("Has Job", "Send Not Pending", 1)

# --- caption (after render and on regenerate)
http("Previews", "GET", R + "/jobs/{{ $json.job_id }}/previews", [1560, 700])
IS_POST = "$('Previews').first().json.post"
IS_OWN = "$('Previews').first().json.own_video"
node("Read Prompt", "readWriteFile", 1.1, {
    "operation": "read",
    "fileSelector": "=/data/prompts/{{ " + IS_POST + " ? 'post_caption_system.txt' : 'caption_system.txt' }}",
    "options": {},
}, [1780, 700])
node("Prompt Text", "extractFromFile", 1.1, {"operation": "text", "options": {}}, [2000, 700])
node("Claude", "httpRequest", 4.2, {
    "method": "POST",
    "url": "https://api.anthropic.com/v1/messages",
    "authentication": "predefinedCredentialType",
    "nodeCredentialType": "anthropicApi",
    "sendHeaders": True,
    "headerParameters": {"parameters": [{"name": "anthropic-version", "value": "2023-06-01"}]},
    "sendBody": True,
    "specifyBody": "json",
    "jsonBody": "={{ JSON.stringify(" + CLAUDE_BODY + ") }}",
    # n8n turns a 4xx into "Bad request - please check your parameters"; the body says what the API rejected
    "options": {"timeout": 180000, "response": {"response": {"neverError": True}}},
}, [2220, 700], AN, onError="continueRegularOutput")
node("Format Caption", "code", 2, {"mode": "runOnceForEachItem", "jsCode": FORMAT_CAPTION}, [2440, 700])
pg("Save Caption",
   "UPDATE reels.jobs SET caption = $1, status = 'pending' WHERE id = $2 RETURNING id AS job_id, caption, attempts",
   "[$json.caption, $json.job_id]", [2660, 700])
switch("Is Regeneration", "(" + IS_POST + " ? 2 : " + IS_OWN + " ? 4 : 0) + (" + P + ".kind === 'r' ? 1 : 0)", 6,
       [2880, 700])
JOB = "$('Save Caption').first().json"


def keyboard(job, montage=True):
    """A finished video the owner sent has no other variants and no changes."""
    job_id = "{{ " + job + ".job_id }}"
    rows = [
        static_row(("Опублікувати", "=a:" + job_id), ("Відхилити", "=x:" + job_id)),
        static_row(("Новий підпис", "=r:" + job_id)),
        static_row(("Інший варіант", "=n:" + job_id), ("Правки", "=e:" + job_id)),
        static_row(("Музика", "=m:" + job_id)),
    ]
    return {"rows": rows if montage else rows[:2] + rows[3:]}


SEND_VIDEO = send_video("Send Video", JOB + ".job_id", [3100, 600], caption=SOUND_HINT)
send("Send Caption", JOB + ".caption" + ESC, [3320, 600], keyboard=keyboard(JOB), html=True)
edit("Edit Caption", JOB + ".caption", [3100, 800], keyboard=keyboard(JOB))
link("Render", "Previews")
link("Has Job", "Previews")
link("Previews", "Read Prompt")
MONTAGE_INSTRUCTIONS = "SELECT (SELECT value FROM reels.settings WHERE key = 'montage_instructions') AS value"
pg("Caption Instructions", "SELECT (SELECT value FROM reels.settings WHERE key = $1) AS value",
   "[" + IS_POST + " ? 'post_caption_instructions' : 'caption_instructions']", [2110, 860])
link("Read Prompt", "Prompt Text")
link("Prompt Text", "Caption Instructions")
link("Caption Instructions", "Claude")
link("Claude", "Format Caption")
link("Format Caption", "Save Caption")
link("Save Caption", "Is Regeneration")
link("Is Regeneration", SEND_VIDEO, 0)
link("Send Video", "Send Caption")
link("Is Regeneration", "Edit Caption", 1)
SEND_OWN_VIDEO = send_video("Send Own Video", JOB + ".job_id", [3100, 1120])
send("Send Own Caption", JOB + ".caption" + ESC, [3320, 1120], keyboard=keyboard(JOB, montage=False), html=True)
edit("Edit Own Caption", JOB + ".caption", [3100, 1280], keyboard=keyboard(JOB, montage=False))
link("Is Regeneration", SEND_OWN_VIDEO, 4)
link("Send Own Video", "Send Own Caption")
link("Is Regeneration", "Edit Own Caption", 5)
ITEMS = "$('Previews').first().json.items"
# an album needs 2 to 10 photos, so a single photo goes on its own
proxy("Send Album", "{{ " + ITEMS + ".length > 1 ? 'sendMediaGroup' : 'sendPhoto' }}",
      ITEMS + ".length > 1 ? { chat_id: " + P + ".chat_id, media: " + ITEMS
      + ".map((i) => ({ type: 'photo', media: 'file://' + i.path })) } "
      ": { chat_id: " + P + ".chat_id, photo: 'file://' + " + ITEMS + "[0].path }", [3100, 440])
proxy("Send Post Caption", "sendMessage",
      "{ chat_id: " + P + ".chat_id, text: " + JOB + ".caption, reply_markup: " + post_keyboard(JOB + ".job_id", ITEMS, "[].concat($('Send Album').first().json.result).map((m) => m.message_id)")
      + " }", [3320, 440])
proxy("Edit Post Caption", "editMessageText",
      "{ chat_id: " + P + ".chat_id, message_id: " + P + ".message_id, text: " + JOB + ".caption, "
      "reply_markup: " + P + ".markup }", [3100, 960])
link("Is Regeneration", "Send Album", 2)
link("Send Album", "Send Post Caption")
link("Is Regeneration", "Edit Post Caption", 3)

# --- f:<job_id>-<photo>-<fit>: fit one photo of a post another way
FIT = P + ".arg.split('-')"
pg("Fit Job",
   "SELECT id AS job_id FROM reels.jobs WHERE id = $1 AND chat_id = $2 AND status = 'pending' AND template = 'post'",
   "[" + FIT + "[0], " + P + ".chat_id]", [900, 3400])
switch("Has Fit Job", "$json.job_id ? 0 : 1", 2, [1120, 3400])
http("Refit Photo", "PUT", R + "/posts/{{ $json.job_id }}/photos/{{ " + FIT + "[1] }}", [1340, 3400],
     body="{ fit: " + FIT + "[2] }", onError="continueErrorOutput")
REFIT = "$('Refit Photo').first().json"
proxy("Edit Photo", "editMessageMedia",
      "{ chat_id: " + P + ".chat_id, message_id: Number(" + FIT + "[3]), "
      "media: { type: 'photo', media: 'file://' + " + REFIT + ".items[" + FIT + "[1] - 1].path } }", [1560, 3400])
# only the mark moves to the chosen fit of this photo; every button keeps its photo's message id
proxy("Edit Fit Keyboard", "editMessageReplyMarkup",
      "{ chat_id: " + P + ".chat_id, message_id: " + P + ".message_id, reply_markup: { inline_keyboard: "
      + P + ".markup.inline_keyboard.map((row) => row.map((b) => { "
      "const m = /^f:\\d+-(\\d+)-([a-z]+)-\\d+$/.exec(b.callback_data ?? ''); "
      "return m && m[1] === " + FIT + "[1] ? { ...b, text: (m[2] === " + FIT + "[2] ? '• ' : '') + m[1] + ': ' + "
      + FIT_LABELS + "[m[2]] } : b; })) } }", [1780, 3400])
send("Send Not Pending", "'Це вже опубліковано, відхилено або видалено за давністю.'", [1340, 3560], keys=None)
link("Route", "Fit Job", KINDS.index("f"))
link("Fit Job", "Has Fit Job")
link("Has Fit Job", "Refit Photo", 0)
link("Has Fit Job", "Send Not Pending", 1)
link("Refit Photo", "Edit Photo", 0)
link("Edit Photo", "Edit Fit Keyboard")
link("Refit Photo", "Send Failed", 1)

# --- m:<job_id>, a reply to the music message, u:<job_id>-<audio_id>: the licensed track of a Reel (0: its own sound)
MUSIC_JOB = P + ".arg.split('-')[0]"
pg("Music Job",
   "SELECT id AS job_id FROM reels.jobs WHERE id = $1 AND chat_id = $2 AND status = 'pending' AND template <> 'post'",
   "[" + MUSIC_JOB + ", " + P + ".chat_id]", [900, 3720])
switch("Has Music Job", "!$json.job_id ? 2 : " + P + ".kind === 'u' ? 1 : 0", 3, [1120, 3720])
http("Search Audio", "GET", R + "/jobs/{{ $json.job_id }}/audio"
     "{{ " + P + ".kind === 'music' ? '?q=' + encodeURIComponent(" + P + ".text) : '' }}", [1340, 3640],
     onError="continueErrorOutput")


def music_text(job_id, selected, found):
    """The Reel the message is for comes first: a reply to it searches music for that Reel."""
    return (
        "'" + MUSIC_REQUEST + " ' + " + job_id + " + '. Зараз: ' + (" + selected + " ? " + selected + ".title + ' — ' + "
        + selected + ".artist : 'власний звук') + (" + found + " ? '' : '\\nНічого не знайдено.') + "
        "'\\nОбери трек або відповідай на це повідомлення назвою для пошуку.'"
    )


AUDIO = "$('Search Audio').first().json"
proxy("Send Music List", "sendMessage",
      "{ chat_id: " + P + ".chat_id, text: " + music_text(AUDIO + ".job_id", AUDIO + ".selected", AUDIO + ".tracks.length")
      + ", reply_markup: { inline_keyboard: [...(" + AUDIO + ".tracks.map((t) => [{ "
      "text: ((" + AUDIO + ".selected?.id === t.id ? '• ' : '') + t.title + ' — ' + t.artist + ' ('"
      " + Math.floor(t.duration_ms / 60000) + ':' + String(Math.floor(t.duration_ms / 1000) % 60).padStart(2, '0') + ')')"
      ".slice(0, 64), callback_data: 'u:' + " + AUDIO + ".job_id + '-' + t.id }])), "
      "[{ text: (" + AUDIO + ".selected ? '' : '• ') + 'Власний звук', callback_data: 'u:' + " + AUDIO + ".job_id + '-0' }]] } }",
      [1560, 3640])
AUDIO_ID = P + ".arg.split('-')[1]"
http("Choose Audio", "PUT", R + "/jobs/{{ $json.job_id }}/audio", [1340, 3800],
     body="{ audio_id: " + AUDIO_ID + " === '0' ? null : " + AUDIO_ID + " }", onError="continueErrorOutput")
CHOSEN = "$('Choose Audio').first().json"
# the mark moves to the chosen button; the list itself stays as it was found
proxy("Edit Music List", "editMessageText",
      "{ chat_id: " + P + ".chat_id, message_id: " + P + ".message_id, text: "
      + music_text(CHOSEN + ".job_id", CHOSEN + ".selected", "true") + ", reply_markup: { inline_keyboard: "
      + P + ".markup.inline_keyboard.map((row) => row.map((b) => ({ ...b, "
      "text: (b.callback_data === " + P + ".query_data ? '• ' : '') + b.text.replace(/^• /, '') }))) } }",
      [1560, 3800])
for kind in ("m", "u", "music"):
    link("Route", "Music Job", KINDS.index(kind))
link("Music Job", "Has Music Job")
link("Has Music Job", "Search Audio", 0)
link("Has Music Job", "Choose Audio", 1)
link("Has Music Job", "Send Not Pending", 2)
link("Search Audio", "Send Music List", 0)
link("Search Audio", "Send Failed", 1)
link("Choose Audio", "Edit Music List", 0)
link("Choose Audio", "Send Failed", 1)

# --- n:<job_id>: re-render the same job with the next template of the same kind
pg("Variant Job",
   "SELECT id AS job_id, template FROM reels.jobs WHERE id = $1 AND chat_id = $2 AND status = 'pending'",
   "[$json.arg, $json.chat_id]", [900, 1980])
switch("Has Variant", "!$json.job_id ? 1 : " + P + ".kind !== 'change' ? 0 : $json.template === 'ai' ? 2 : 1", 3,
       [1120, 1980])
http("Next Template", "GET", R + "/jobs/{{ $json.job_id }}/templates/next?after={{ $json.template }}", [1340, 1980],
     onError="continueErrorOutput")
pg("Set Variant",
   "UPDATE reels.jobs SET template = $1 WHERE id = $2 RETURNING id AS job_id, template, caption",
   # a change keeps the job's ai template, checked in Has Variant; here $json is the reply sent before
   "[" + P + ".kind === 'change' ? 'ai' : $json.template, " + P + ".arg]", [1560, 1980])
http("Render Variant", "POST", R + "/render", [1780, 1980],
     body="{ job_id: $json.job_id, template: $json.template }", timeout=1800000, onError="continueErrorOutput")
VARIANT = "$('Set Variant').first().json"
SEND_VARIANT_VIDEO = send_video("Send Variant Video", VARIANT + ".job_id", [2000, 1980], caption=SOUND_HINT)
send("Send Variant Caption", VARIANT + ".caption" + ESC, [2220, 1980], keyboard=keyboard(VARIANT), html=True)
link("Route", "Variant Job", KINDS.index("n"))
link("Variant Job", "Has Variant")
link("Has Variant", "Next Template")
link("Has Variant", "Send Not Pending", 1)
send("Send Changing", "'Вношу правки...'", [1340, 1860], keys=None)
link("Has Variant", "Send Changing", 2)
link("Send Changing", "Set Variant")
link("Next Template", "Set Variant")
switch("Is AI Variant", "$json.template === 'ai' ? 1 : 0", 2, [1670, 1980])
link("Set Variant", "Is AI Variant")
link("Is AI Variant", "Render Variant", 0)
link("Render Variant", SEND_VARIANT_VIDEO)
link("Send Variant Video", "Send Variant Caption")
for failing in ("Next Template", "Render Variant"):
    link(failing, "Send Failed", 1)

# --- e:<job_id>: ask what to change in a Reel; the reply goes through the variant flow above
pg("Change Job",
   "SELECT id AS job_id FROM reels.jobs WHERE id = $1 AND chat_id = $2 AND status = 'pending' AND template = 'ai'",
   "[$json.arg, $json.chat_id]", [900, 1820])
switch("Has Change Job", "$json.job_id ? 0 : 1", 2, [1120, 1820])
node("Send Change Request", "telegram", 1.2, {
    "operation": "sendMessage",
    "chatId": "={{ " + P + ".chat_id }}",
    "text": "={{ '" + CHANGE_REQUEST + " ' + $json.job_id + '. Відповідай на це повідомлення, що змінити у відео, "
            "будь-якою мовою.' }}",
    "replyMarkup": "forceReply",
    "forceReply": {"force_reply": True},
    "additionalFields": {"appendAttribution": False},
}, [1340, 1820], TG)
link("Route", "Change Job", KINDS.index("e"))
link("Change Job", "Has Change Job")
link("Has Change Job", "Send Change Request", 0)
link("Has Change Job", "Send Not Pending", 1)
link("Route", "Variant Job", KINDS.index("change"))

# --- every day: jobs untouched for 3 days are deleted with their videos, and their buttons stop working
node("Daily", "scheduleTrigger", 1.2, {"rule": {"interval": [{"triggerAtHour": 4}]}}, [220, 4100])
http("Delete Old Jobs", "DELETE", R + "/jobs?inactive_days=3", [440, 4100])
pg("Mark Expired",
   "UPDATE reels.jobs SET status = 'expired' WHERE id = ANY(string_to_array($1, ',')::bigint[]) AND status = 'pending'",
   "[$json.removed.join(',')]", [660, 4100])
link("Daily", "Delete Old Jobs")
link("Delete Old Jobs", "Mark Expired")

# --- template ai: the model picks the switches and effects, for a new job and for each next variant
def claude(name, body, pos):
    return node(name, "httpRequest", 4.2, {
        "method": "POST",
        "url": "https://api.anthropic.com/v1/messages",
        "authentication": "predefinedCredentialType",
        "nodeCredentialType": "anthropicApi",
        "sendHeaders": True,
        "headerParameters": {"parameters": [{"name": "anthropic-version", "value": "2023-06-01"}]},
        "sendBody": True,
        "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify(" + body + ") }}",
        "options": {"timeout": 600000},
    }, pos, AN, onError="continueErrorOutput")


def claude_montage(name, fix, pos):
    return claude(name, MONTAGE_BODY.replace("__FIX__", fix), pos)


# a second video is a Reel whose editing to copy: analysed once per job, before its first montage
http("Style", "GET", R + "/jobs/{{ $json.job_id }}/style", [1340, 2040], onError="continueErrorOutput")
switch("Needs Style", "$json.needed ? 1 : 0", 2, [1450, 2040])
node("Read Style Prompt", "readWriteFile", 1.1,
     {"operation": "read", "fileSelector": "/data/prompts/style_system.txt", "options": {}}, [1560, 2040])
node("Style Prompt Text", "extractFromFile", 1.1, {"operation": "text", "options": {}}, [1780, 2040])
claude("Claude Style", STYLE_BODY, [2000, 2040])
http("Save Style", "PUT", R + "/jobs/{{ $('Style').first().json.job_id }}/style", [2220, 2040],
     body="JSON.parse($json.content.find((b) => b.type === 'text').text)", onError="continueErrorOutput")


def progress(name, text, pos):
    """Tells the chat a long step begins. Placed above that step, so n8n runs it first."""
    return proxy(name, "sendMessage", "{ chat_id: " + P + ".chat_id, text: " + text + " }", pos,
                 onError="continueRegularOutput")


# the limits are the timeouts of the steps: past them the chat gets an error
progress("Send Studying", "'Вивчаю приклад, до 10 хв.'", [1560, 1940])
progress("Send Planning", "'Придумую монтаж, до 10 хв.'", [2220, 2100])
progress("Send Drawing", "'Малюю відео, до 30 хв.'", [2440, 2100])
progress("Send Fixing",
         "'Відео не вийшло: ' + String($json.error?.message ?? $json.error ?? 'невідома помилка').slice(0, 500) "
         "+ '\\nВиправляю монтаж, до 10 хв.'", [2660, 2300])
link("Needs Style", "Send Studying", 1)
link("Montage Instructions", "Send Planning")
link("Claude Montage", "Send Drawing")
link("Render AI", "Send Fixing", 1)
link("Fix Montage", "Send Drawing")
link("Is AI", "Style", 1)
link("Is AI Variant", "Style", 1)
link("Style", "Needs Style")
link("Needs Style", "Beats", 0)
link("Needs Style", "Read Style Prompt", 1)
link("Read Style Prompt", "Style Prompt Text")
link("Style Prompt Text", "Claude Style")
link("Claude Style", "Save Style")
link("Save Style", "Beats")
for failing in ("Style", "Claude Style", "Save Style"):
    link(failing, "Send Failed", 1)
    link(failing, "Mark Failed", 1)

http("Beats", "GET", R + "/jobs/{{ $json.job_id }}/beats", [1340, 2200], onError="continueErrorOutput")
http("Montage Previews", "GET", R + "/jobs/{{ $json.job_id }}/material", [1560, 2200])
node("Read Montage Prompt", "readWriteFile", 1.1,
     {"operation": "read", "options": {},
      "fileSelector": "=/data/prompts/{{ $('Beats').first().json.style ? 'animation_system.txt' : 'montage_system.txt' }}"},
     [1780, 2200])
node("Montage Prompt Text", "extractFromFile", 1.1, {"operation": "text", "options": {}}, [2000, 2200])


def render_ai(name, pos):
    return http(name, "POST", R + "/render", pos,
                body="{ job_id: $('Beats').first().json.job_id, template: 'ai', "
                     "[$('Beats').first().json.style ? 'animation' : 'montage']: "
                     "JSON.parse($json.content.find((b) => b.type === 'text').text) }",
                timeout=1800000, onError="continueErrorOutput")


claude_montage("Claude Montage", "", [2220, 2200])
render_ai("Render AI", [2440, 2200])
# the model sometimes misplaces a switch; it gets one retry with the renderer's reason
claude_montage("Fix Montage", FIX_TEXT, [2660, 2400])
render_ai("Render AI Fix", [2880, 2400])
switch("After AI", "['n', 'change'].includes(" + P + ".kind) ? 1 : 0", 2, [3100, 2200])
link("Beats", "Montage Previews")
link("Montage Previews", "Read Montage Prompt")
link("Read Montage Prompt", "Montage Prompt Text")
pg("Montage Instructions", MONTAGE_INSTRUCTIONS, "[]", [2110, 2360])
link("Montage Prompt Text", "Montage Instructions")
link("Montage Instructions", "Claude Montage")
link("Claude Montage", "Render AI")
link("Render AI", "After AI")
link("Render AI", "Fix Montage", 1)
link("Fix Montage", "Render AI Fix")
link("Render AI Fix", "After AI")
link("After AI", "Previews", 0)
link("After AI", SEND_VARIANT_VIDEO, 1)
for failing in ("Beats", "Claude Montage", "Fix Montage", "Render AI Fix"):
    link(failing, "Send Failed", 1)
    link(failing, "Mark Failed", 1)

# --- /prompt, p:<c|m><edit|clear> for captions or montage, and the reply with new instructions
pg("Get Instructions",
   "SELECT (SELECT value FROM reels.settings WHERE key = 'caption_instructions') AS caption, "
   "(SELECT value FROM reels.settings WHERE key = 'montage_instructions') AS montage, "
   "(SELECT value FROM reels.settings WHERE key = 'post_caption_instructions') AS post", "[]", [900, 2600])
send("Send Prompt Menu",
     "'Твої інструкції для підписів і хештегів:\\n' + ($json.caption ?? '(немає)') + "
     "'\\n\\nТвої інструкції для монтажу:\\n' + ($json.montage ?? '(немає)') + "
     "'\\n\\nТвої інструкції для підписів постів і хештегів:\\n' + ($json.post ?? '(немає)')", [1120, 2600],
     keyboard={"rows": [
         static_row(("Змінити підписи", "p:cedit"), ("Скинути підписи", "p:cclear")),
         static_row(("Змінити монтаж", "p:medit"), ("Скинути монтаж", "p:mclear")),
         static_row(("Змінити підписи постів", "p:pedit"), ("Скинути підписи постів", "p:pclear")),
     ]})
link("Route", "Get Instructions", KINDS.index("prompt"))
link("Get Instructions", "Send Prompt Menu")

switch("Prompt Action", "$json.arg.endsWith('edit') ? 0 : 1", 2, [900, 2760])
node("Send Edit Request", "telegram", 1.2, {
    "operation": "sendMessage",
    "chatId": "={{ " + P + ".chat_id }}",
    "text": "={{ ({ cedit: '" + PROMPT_REQUEST + "', medit: '" + MONTAGE_REQUEST + "', pedit: '" + POST_PROMPT_REQUEST
            + "' })[" + P + ".arg] + "
            f"' (будь-якою мовою, до {MAX_INSTRUCTIONS} символів). Вони замінять твої поточні інструкції.' }}}}",
    "replyMarkup": "forceReply",
    "forceReply": {"force_reply": True},
    "additionalFields": {"appendAttribution": False},
}, [1120, 2760], TG)
pg("Clear Instructions",
   "WITH cleared AS (DELETE FROM reels.settings WHERE key = $1) SELECT 1 AS done",
   "[({ cclear: 'caption_instructions', mclear: 'montage_instructions', pclear: 'post_caption_instructions' })["
   + P + ".arg]]", [1120, 2920])
edit("Edit Cleared",
     "'Інструкції скинуто. ' + ({ cclear: 'Підписи', mclear: 'Монтажі', pclear: 'Підписи постів' })[" + P
     + ".arg] + ' тепер робляться за стандартним промптом.'",
     [1340, 2920])
link("Route", "Prompt Action", KINDS.index("p"))
link("Prompt Action", "Send Edit Request", 0)
link("Prompt Action", "Clear Instructions", 1)
link("Clear Instructions", "Edit Cleared")

switch("Instructions Fit", f"$json.text.length <= {MAX_INSTRUCTIONS} ? 0 : 1", 2, [900, 3080])
pg("Save Instructions",
   "INSERT INTO reels.settings (key, value) VALUES ($1, $2) "
   "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value RETURNING value",
   "[" + P + ".key, " + P + ".text]", [1120, 3080])
send("Send Saved",
     P + ".key === 'montage_instructions' "
     "? 'Збережено. Нові монтажі та їхні інші варіанти робитимуться за цими інструкціями.' "
     ": 'Збережено. Нові підписи робитимуться за цими інструкціями; кнопка Новий підпис застосує їх до вже готового.'",
     [1340, 3080])
send("Send Too Long",
     f"'Задовго: ' + {P}.text.length + ' символів, ліміт {MAX_INSTRUCTIONS}. Нічого не збережено.'",
     [1120, 3240])
link("Route", "Instructions Fit", KINDS.index("setprompt"))
link("Instructions Fit", "Save Instructions", 0)
link("Save Instructions", "Send Saved")
link("Instructions Fit", "Send Too Long", 1)

# --- a:<job_id>, x:<job_id>
pg("Decide",
   "UPDATE reels.jobs SET status = $1 WHERE id = $2 AND chat_id = $3 AND status = 'pending' "
   "RETURNING id AS job_id, status, caption, template",
   "[$json.kind === 'a' ? 'approved' : 'rejected', $json.arg, $json.chat_id]", [900, 1340])
switch("Decision",
       "$json.status === 'rejected' ? 1 : $json.status !== 'approved' ? 2 : $json.template === 'post' ? 3 : 0", 4,
       [1120, 1340])
DECIDED = "$('Decide').first().json"
edit("Edit Decision", DECIDED + ".caption + '\\n\\nвідхилено'", [1560, 1340])
link("Route", "Decide", KINDS.index("a"))
link("Route", "Decide", KINDS.index("x"))
link("Decide", "Decision")
link("Decision", "Caption Ready", 0)
link("Decision", "Edit Decision", 1)

switch("Caption Ready", DECIDED + ".caption && !" + DECIDED + f".caption.startsWith('{CAPTION_UNAVAILABLE}') && !"
       + DECIDED + f".caption.startsWith('{OLD_CAPTION_UNAVAILABLE}') ? 0 : 1", 2,
       [1340, 1500])
http("Publish", "POST", R + "/jobs/{{ " + DECIDED + ".job_id }}/publish", [1560, 1500],
     body="{ caption: " + DECIDED + ".caption }", timeout=600000, onError="continueErrorOutput")
edit("Edit Published", DECIDED + ".caption + '\\n\\nОпубліковано: ' + $json.permalink", [1780, 1420])
# a post that did not go out can be approved again
UNAPPROVE = "UPDATE reels.jobs SET status = 'pending' WHERE id = $1 AND status = 'approved' RETURNING id AS job_id"
pg("Unapprove", UNAPPROVE, "[" + DECIDED + ".job_id]", [1780, 1580])
send("Send Publish Failed",
     "('Не вдалося опублікувати: ' + String($('Publish').first().json.error?.message ?? 'невідома помилка').slice(0, 500))"
     + ESC + " + '\\nНатисни Опублікувати, щоб спробувати ще раз.'", [2000, 1580], html=True, keys=None)
pg("Unapprove Caption", UNAPPROVE, "[" + DECIDED + ".job_id]", [1560, 1660])
send("Send Caption First", "'Підпис не готовий: спершу натисни Новий підпис.'", [1780, 1660], keys=None)
link("Decision", "Caption Ready", 3)
link("Caption Ready", "Publish", 0)
link("Publish", "Edit Published", 0)
link("Publish", "Unapprove", 1)
link("Unapprove", "Send Publish Failed")
link("Caption Ready", "Unapprove Caption", 1)
link("Unapprove Caption", "Send Caption First")

# every other request, message and file step that fails is reported too, instead of ending the run in silence;
# not the daily cleanup, which has no chat, nor edits, which Telegram refuses when a button changes nothing
UNREPORTED = {"Send Failed", "Delete Old Jobs", "Edit Photo", "Edit Fit Keyboard", "Edit Music List"}
for n in nodes:
    kind = n["type"].rsplit(".", 1)[-1]
    if (
        kind in ("httpRequest", "telegram", "readWriteFile", "extractFromFile")
        and "onError" not in n and n["name"] not in UNREPORTED
    ):
        n["onError"] = "continueErrorOutput"
        link(n["name"], "Send Failed", 1)

workflow = [{
    "id": "reelsTelegram0001",
    "name": "Reels Telegram",
    "active": False,
    "nodes": nodes,
    "connections": connections,
    "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "none"},
}]
with open(sys.argv[1], "w") as f:
    json.dump(workflow, f, indent=2, ensure_ascii=False)
    f.write("\n")
print(len(nodes), "nodes")
