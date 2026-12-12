import logging
import os
import re
from difflib import get_close_matches
from functools import lru_cache

from utils.config import Config

# Common typo corrections for voice/typing errors
TYPO_MAP = {
    "plya": "play", "paly": "play", "plae": "play",
    "nex6t": "next", "nexr": "next", "neext": "next", "nxt": "next",
    "previos": "previous", "previus": "previous",
    "fullscreen": "full screen", "fullscrn": "full screen",
    "youtbe": "youtube", "yotube": "youtube", "ytube": "youtube",
    "ply": "play", "palay": "play", "pla": "play",
    "sng": "song", "sogn": "song",
    "volme": "volume", "vlume": "volume",
    "brghtness": "brightness", "brigtness": "brightness",
    "openn": "open", "opne": "open",
    "closse": "close", "clsoe": "close",
    "searh": "search", "serach": "search", "sarch": "search",
    "timwe": "timer", "tiemr": "timer", "tmer": "timer", "timmer": "timer",
    "seting": "setting", "settign": "setting",
    "secnd": "second", "secod": "second", "seond": "second", "secound": "second",
    "alaram": "alarm", "alarma": "alarm",
    # Mail typos / voice errors
    "hek": "check", "chek": "check", "chck": "check",
    "mial": "mail", "maill": "mail", "emal": "email", "emial": "email",
    "snend": "send", "sned": "send",
    "rply": "reply", "repply": "reply",
    "srch": "search", "serch": "search",
    "dleete": "delete", "delet": "delete",
    "archve": "archive", "archiev": "archive",
    "remnder": "reminder", "remindr": "reminder", "remider": "reminder",
    "weahter": "weather", "wether": "weather", "wheather": "weather",
    "genrate": "generate", "generat": "generate", "generete": "generate",
    "imag": "image", "imege": "image", "imge": "image",
    "clipoard": "clipboard", "clipbard": "clipboard", "clibpard": "clipboard",
    "dictonary": "dictionary", "defination": "definition", "definiton": "definition",
    "diction": "diction", "dictation": "dictation",  # prevent difflib false positive
    "time": "time", "times": "times",  # prevent difflib false positives
    "synonim": "synonym", "synonymns": "synonyms", "anonim": "antonym",
    "passwrd": "password", "passsword": "password", "pasword": "password",
    "qr": "qr code", "qrcde": "qr code",
    "pomodoro": "pomodoro", "pmodoro": "pomodoro", "pomodor": "pomodoro",
    "color": "color", "colour": "color",
    "lorem": "lorem", "lorum": "lorem",
    "uuidd": "uuid", "uid": "uuid",
    "bmi": "bmi", "bmri": "bmi",
    "toip": "tip", "tipp": "tip",
    "dictionnary": "dictionary",
    "encooder": "encoder", "deccoder": "decoder",
    "jokke": "joke", "joookes": "jokes",
    "quoote": "quote", "qoutes": "quotes",
    "faxct": "fact", "faccts": "facts",
    "agee": "age", "agge": "age",
    "ip": "ip",
    "txt": "text", "tect": "text", "texit": "text",
    "jsn": "json", "jsoon": "json",
    "hashh": "hash", "haash": "hash",
    "morse": "morse", "morss": "morse",
    # Common voice command typos
    "tha": "the", "thet": "the", "teh": "the",
    "opended": "opened", "opend": "opened", "openned": "opened", "opeen": "opened", "seach": "search",
    "crhome": "chrome", "chorme": "chrome", "chrme": "chrome",
    "borwser": "browser", "broser": "browser", "broswe": "browser",
    "calender": "calendar", "calander": "calendar", "calandar": "calendar",
    "xcalender": "xcalendar", "xcalander": "xcalendar",
    "runn": "run", "rrun": "run",
    "lauch": "launch", "launche": "launch", "laucnh": "launch",
    "buid": "build", "buildd": "build",
    "creat": "create", "cretae": "create",
    # Desktop / location typos
    "destop": "desktop", "deskop": "desktop", "desktoop": "desktop",
    # YouTube typos (covers "next song in u tube" → "next song in youtube")
    "utube": "youtube", "youttube": "youtube",
    # Navigation/control
    "nextt": "next", "nex": "next",
    # Concatenated voice tokens
    "applicationfor": "application for", "appfor": "app for",
}


# Natural language override patterns: (pattern, intent, confidence)
# Checked BEFORE compiled triggers to intercept conversational phrasing.
NL_OVERRIDES = [
    # ── "go to sleep" = stop listening until the wake word (it used to EXIT Flexie). The PC's own sleep stays
    #    "sleep" / "put the pc to sleep" (power). ──
    (r"^\s*(?:hey\s+|ok(?:ay)?\s+)?(?:flexi\w*[, ]*)?(?:you\s+can\s+|please\s+)?(?:go\s+(?:back\s+)?to\s+sleep|take\s+a\s+(?:nap|rest)"
     r"|stop\s+listening(?:\s+for\s+now)?|go\s+idle|sleep\s+now)(?:\s+(?:now|flexi\w*|please))?\W*$", "flexie_sleep", 0.98),
    # ── Bare stop-words are control words, never "close an app named <nothing>" ──
    (r"^(?:please\s+)?(?:stop|stop\s+it|stop\s+that|stop\s+talking|stop\s+speaking|be\s+quiet|shut\s+up|enough)[.!]?$", "conversational", 0.9),
    # ── Questions about Flexie's memory are recall, never web research ("memory search for ...") ──
    (r"\b(?:what|which|list|show|tell\s+me)\b.*\b(?:i\s+(?:have\s+)?(?:asked|told|wanted|said)|did\s+i\s+(?:ask|tell))\b"
     r".*\b(?:remember|memori[sz]e|keep\s+in\s+mind)\b"
     r"|\bwhat\s+(?:all\s+)?(?:do|did|have)\s+you\s+(?:remember(?:ed)?|stored|saved|memori[sz]ed)\b"
     r"|^\s*(?:memory\s+search|search\s+(?:your|my)\s+memor(?:y|ies))\b"
     r"|\b(?:list|show|tell\s+me|read)\s+(?:me\s+)?(?:all\s+)?(?:my|your|the)\s+(?:saved\s+)?memor(?:y|ies)\b"
     r"|\bdo\s+you\s+(?:have|keep)\s+(?:any\s+)?memor(?:y|ies)\b",
     "memory", 0.97),
    # ── "do you have a calendar?", "are you able to ...", "how do you decide what to do": self-knowledge, not search ──
    (r"^\s*(?:hey\s+|hi\s+)?(?:flexi(?:e|ee)?\W*\s*)?(?:so\s+)?(?:do\s+you\s+(?:have|support|know\s+how\s+to|offer)"
     r"|are\s+you\s+able\s+to|is\s+there\s+(?:a|an|any)\s+(?:way|command|feature|option)\s+(?:to|for)"
     r"|can\s+you\s+(?:also\s+|even\s+)?(?:do|handle|support|manage))\b(?!\s+(?:any|some)\s+(?:memor|time\b))",
     "awareness", 0.96),
    (r"\bhow\s+(?:do|does)\s+(?:you|flexie)\s+(?:decide|choose|pick|understand|know\s+what|work|process)\b"
     r"|\bwhat\s+(?:model|ai|llm|brain)\s+are\s+you\s+using\b|\bis\s+laya\s+(?:on|off|running|enabled)\b",
     "awareness", 0.96),
    # ── "delete the file report.pdf", "remove my file notes.txt", "delete report.pdf" (the handler still confirms) ──
    (r"^\s*(?:please\s+)?(?:delete|remove|erase|trash)\s+(?:the\s+|my\s+|this\s+)?(?:file|folder|directory)\s+\S", "file_delete", 0.95),
    (r"^\s*(?:please\s+)?(?:delete|remove|erase|trash)\s+(?:the\s+|my\s+)?(?:file\s+)?[\w\-. ]{1,60}?\.(?:pdf|docx?|xlsx?|pptx?|txt|csv|json|zip|rar|7z|png|jpe?g|gif|mp[34]|wav|py|js|html?|md|log)(?:\s+(?:file|from\s+.+))?\s*$", "file_delete", 0.95),
    # ── Screen capture / weather phrasing ──
    (r"\bsummari[sz]e\s+(?:what'?s\s+on\s+)?(?:my\s+|the\s+|this\s+)?(?:screen|display|desktop)\b", "vision_analyze", 0.98),
    (r"\b(?:take|capture|grab)\s+(?:a\s+)?(?:picture|photo|snapshot|pic)\s+of\s+(?:my\s+|the\s+)?(?:screen|desktop|display)\b", "vision_capture", 0.97),
    (r"\bis\s+it\s+(?:going\s+to\s+be|gonna\s+be)\s+(?:\w+\s+)?(?:hot|cold|warm|rainy|sunny|cloudy|windy|snowy)\b", "weather", 0.95),
    # ── "open chrome and search for X" is ONE app request (browser + search), not research ──
    (r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(?:chrome|edge|firefox|browser)\s+(?:and\s+)?(?:search\s+(?:for\s+)?|google\s+|look\s+up\s+|find\s+)\S", "app_op", 0.97),
    # ── Download images (search words or a page URL) ──
    (r"\b(?:download|save|get|fetch|grab)\s+(?:me\s+)?(?:(?:\d{1,2}|a|an|some|all|the|few|several|more)\s+)?(?:\w+\s+)?(?:images?|pictures?|photos?|pics|wallpapers?)\b", "image_download", 0.97),
    # ── "wrong" only undoes when it is the whole utterance ("wrong", "that's wrong"), never inside a sentence ──
    (r"^(?:please\s+)?(?:take\s+(?:that|it)\s+back|put\s+(?:it|that)\s+back|change\s+(?:it|that)\s+back|undo\s+(?:the\s+)?(?:last\s+)?(?:thing|action|change))\s*$", "undo", 0.97),
    (r"^(?:please\s+)?(?:make\s+(?:it|the\s+screen)\s+)?(?:a\s+(?:bit|little)\s+)?(?:brighter|dimmer|darker)\s*$", "media", 0.97),
    (r"^(?:ok(?:ay)?[, ]+)?(?:that'?s |that is |that was |it'?s )?(?:wrong|a mistake|incorrect)(?: one)?[.!]?$", "undo", 0.9),
    # ── Screen requests: "check my screen", "open vision mode" ──
    (r"\b(?:check|look at|view|inspect|see)\s+(?:my\s+|the\s+)?(?:screen|display|desktop)\b", "vision_analyze", 0.97),
    # ── "vision mode" (the 3D orb page) was removed; the phrase still routes so Flexie can say so ──
    (r"\bvision\s+mode\b|\b(?:open|start|launch|run|enable|activate|turn on|switch to|close|stop|exit|quit|turn off|disable)\s+(?:the\s+)?(?:vision|orb)(?:\s+(?:mode|ui|app|interface))?\b", "vision_mode", 0.98),
    # ── Dismissals: "skip that", "never mind" are acknowledged instantly (no model call) ──
    (r"^(?:ok(?:ay)?\s+|no\s+|yeah\s+)?(?:skip(?:\s+(?:that|those|it|this))?|never\s*mind|forget\s+(?:it|that)|leave\s+it|ignore\s+(?:that|it|this))[.!]?$", "conversational", 0.9),
    # ── Alarm / todo / memory phrasing ──
    (r"\b(?:set|create|make|add)\s+(?:me\s+)?(?:an?\s+|the\s+)?alarm\b", "alarm", 0.97),
    (r"\b(?:show|list|what\s+are|view)\s+(?:me\s+)?(?:all\s+)?(?:my\s+)?(?:alarms|timers)\b", "alarm", 0.95),
    (r"\b(?:show|list|view|read)\s+(?:me\s+)?(?:all\s+)?(?:my\s+)?(?:todos?|to-?do\s+list|tasks)\b", "todo_list", 0.95),
    (r"\b(?:clear|wipe|reset)\s+(?:your\s+|my\s+)?memory\b", "memory", 0.95),
    (r"\b\d+(?:\.\d+)?\s*(?:%|percent)\s+of\s+\d", "calc", 0.95),
    # ── Screen questions ("what's on my screen") must not be eaten by calc's bare "what's" ──
    (r"\b(?:what'?s|what\s+is|describe|read|tell\s+me\s+what'?s)\s+(?:on\s+)?(?:my\s+|the\s+)?screen\b", "vision_analyze", 0.97),
    (r"\bdescribe\s+(?:my\s+|the\s+)?screen\b", "vision_analyze", 0.97),
    # ── "what's the weather (in X)" ──
    (r"\bwhat'?s\s+the\s+weather\b", "weather", 0.97),
    # ── Flexie's OWN voice on/off (text-only replies in the popup). Bare "mute"/"unmute" stay PC volume. ──
    (r"^\s*(?:hey\s+flexi\w*[, ]+)?(?:please\s+)?(?:(?:mute|silence)\s+(?:yourself|your\s+voice|flexi\w*)|"
     r"(?:turn|switch|put)\s+(?:your\s+)?(?:voice|speech)\s+off|(?:turn|switch)\s+off\s+(?:your\s+)?(?:voice|speech)|"
     r"(?:voice|speech)\s+off|text[\s-]*only(?:\s+mode)?|silent\s+mode|"
     r"(?:don'?t|do\s+not|stop)\s+(?:talk|speak)(?:ing)?\s+(?:out\s+loud|aloud|from\s+now(?:\s+on)?)|"
     r"just\s+(?:show|type|write)\s+(?:me\s+)?(?:the\s+)?(?:answers?|replies|text))"
     r"(?:\s+(?:for|until|till)\s+[\w:. ]{1,40})?\W*$", "voice_mute", 0.98),
    # "mute for 5 min 30 sec" / "mute until 6 pm": a timed mute is about Flexie's voice (bare "mute" stays PC volume)
    (r"^\s*(?:hey\s+flexi\w*[, ]+)?(?:please\s+)?(?:mute|silence)(?:\s+(?:me|it|flexi\w*))?\s+(?:for|until|till)\s+[\w:. ]{1,40}\W*$",
     "voice_mute", 0.98),
    (r"^\s*(?:hey\s+flexi\w*[, ]+)?(?:please\s+)?(?:unmute\s+(?:yourself|your\s+voice|flexi\w*)|"
     r"(?:turn|switch|put)\s+(?:your\s+)?(?:voice|speech)\s+(?:back\s+)?on|(?:turn|switch)\s+on\s+(?:your\s+)?(?:voice|speech)|"
     r"(?:voice|speech)\s+(?:back\s+)?on|(?:speak|talk)\s+(?:again|out\s+loud|aloud)|voice\s+mode)\W*$", "voice_unmute", 0.98),
    # ── System volume/audio controls (must fire before any media/youtube fallback) ──
    (r"\b(?:(?:set|turn|increase|decrease|raise|lower|reduce|down|up|change)\s+(?:the\s+)?)?volume\b", "media", 0.99),
    (r"\b(?:volume\s*(?:up|down|to|by|\d+)|mute|unmute|quieter|louder)\b", "media", 0.99),

    # ── Filesystem ops — must fire before any youtube pattern ────────────────
    (r"\b(?:create|make|add)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\b", "file_op", 0.99),

    # ── Open YouTube directly (no play/search) → browser_navigate ────────────
    (r"^(?:open|launch|go\s+to|start)\s+(?:youtube|yt)$", "browser_navigate", 0.99),

    # ── YouTube player controls (fast-path, no LLM) ──────────────────────────
    (r"\b(?:next|skip)\s+(?:song|video|track)\b", "youtube", 0.97),
    (r"\b(?:pause|resume|stop)\s+(?:the\s+)?(?:song|video|music|youtube|playback)\b", "youtube", 0.97),

    # ── "where is my song / what's playing" → youtube ─────────────────────────
    (r"\b(?:where(?:'s| is)\s+(?:my\s+|the\s+)?song|what(?:'s| is)\s+(?:playing|the\s+song|the\s+video|this\s+song)|current(?:ly\s+playing|\s+song|\s+video)|what\s+am\s+i\s+(?:watching|listening))\b", "youtube", 0.97),

    # ── Build/create app shortcuts → dev_build ───────────────────────────────
    # Allows adjectives: "build a complete html css js stopwatch app"
    (r"\b(?:build|create|make|generate)\s+(?:a|an)\s+(?:\w+\s+){0,5}(?:app|application|tool|program|website|web\s+app|stopwatch|calculator|timer|clock|todo|game)\b", "dev_build", 0.96),
    # Bare noun form without "a/an": "make wall clock", "build digital stopwatch"
    (r"\b(?:build|make|create|generate)\s+(?:digital|analog|wall|simple|basic|cool|modern|interactive|responsive)?\s*(?:clock|stopwatch|timer|calculator|todo|dashboard|app|website|tool)\b", "dev_build", 0.94),

    # ── Edit/update/improve existing project → job_fix ───────────────────────
    # "update/edit/modify/improve/add to my project/app" → repair pass, not new build
    (r"\b(?:update|edit|modify|improve|change|fix|add\s+(?:a\s+)?(?:feature|functionality|button|page|section|dark\s+mode|dual\s+theme))\b.{0,40}\b(?:project|app|application|website|code|build)\b", "job_fix", 0.95),
    (r"\b(?:make|add)\b.{0,30}\b(?:dark\s+mode|dual\s+theme|responsive|feature|animation)\b.{0,30}\b(?:in|to|for|my)?\s*(?:the\s+)?(?:project|app|application|website|build|it)\b", "job_fix", 0.93),
    # "make the ui/interface/design/theme" → update existing project styling
    (r"\b(?:make|change|update|improve)\s+(?:the\s+)?(?:ui|interface|frontend|design|style|color\s+scheme|theme|toggle|button|layout)\b.{0,50}", "job_fix", 0.92),
    # "add dual theme/dark mode/feature to it/the app"
    (r"\b(?:add|put|include)\s+(?:a\s+)?(?:dual\s+theme|dark\s+mode|light\s+mode|toggle|feature|button|section|animation|responsive)\b.{0,40}\b(?:in|to|for|my|the|it|this)\b", "job_fix", 0.92),

    # ── Play/watch on YouTube → play_youtube (highest priority) ─────────────
    # Route to play_youtube, NOT youtube, so handle_play_youtube runs
    # (handle_youtube treats "play" as a pause/control keyword — wrong for song requests)
    (r"\b(?:open|launch|start)\s+(?:the\s+)?(?:chrome|browser|edge|firefox)\b.{0,60}\b(?:play|watch)\b.{0,60}\b(?:youtube|yt)\b", "play_youtube", 0.99),
    (r"\b(?:play|watch)\b.{0,60}\b(?:in|on)\s+(?:youtube|yt)\b", "play_youtube", 0.99),
    (r"\b(?:open|launch|start)\s+(?:the\s+)?(?:chrome|browser|edge|firefox)\b.{0,30}\b(?:play|watch)\b", "play_youtube", 0.97),

    # ── Situation-aware browser search (highest priority) ──────────────────
    # "in the opened chrome search for X", "search for X in the opened browser"
    (r"\bin\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\s+(?:search|look|find|go|type|navigate)\b", "browser_search", 0.99),
    (r"\b(?:search|look|find|go)\b.{0,40}\bin\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\b", "browser_search", 0.99),
    (r"\b(?:search|find|look\s+up)\s+.{1,60}\s+(?:using|with|on|in)\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|browser|firefox)\b", "browser_search", 0.98),
    (r"\bsearch\s+(?:for\s+)?.+\s+in\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|it|the\s+browser)\b", "browser_search", 0.98),

    # Alarm / Timer / Time
    (r"^(?:please\s+)?(?:what(?:'?s|\s+is)\s+(?:the\s+|today'?s\s+)?(?:date|day)(?:\s+(?:today|now|is\s+it))?|today'?s\s+date|what\s+day\s+(?:is\s+(?:it|today)|of\s+the\s+week)|which\s+day\s+is\s+(?:it|today)|tell\s+me\s+(?:the|today'?s)\s+date)\s*\??$", "alarm", 0.95),
    (r"^(?:please\s+)?(?:pause|resume|play|continue|previous|next|skip)(?:\s+(?:the\s+)?(?:music|song|track|video|playback|player|media))?\s*$", "media", 0.95),
    (r"\b(?:wi-?fi|internet|network)\s+(?:status|connection)\b|\bam\s+i\s+(?:online|connected)\b|\bis\s+(?:the\s+)?(?:wi-?fi|internet)\s+(?:on|working|connected|up)\b", "status", 0.95),
    (r"\b(what(?:'?s|\s+is)\s+(?:the\s+)?time|current\s+time|tell\s+me\s+(?:the\s+)?time|time\s+is\s+it|whats?\s+the\s+time|what\s+hour)\b", "alarm", 0.95),
    (r"\b(set|start|begin|create|put|make)\s+(?:a\s+)?(?:timer|countdown|alarm|wake)\b", "alarm", 0.9),
    (r"\b(stop|cancel|clear|end|kill)\s+(?:the\s+)?(?:timer|alarm|countdown)\b", "alarm", 0.9),
    (r"\b(how\s+(?:long|much\s+time)\s+(?:left|remaining|until|till))\b", "alarm", 0.9),

    # Weather
    (r"\b(how'?s?\s+(?:the\s+)?weather|is\s+it\s+(?:raining|snowing|sunny|cold|hot|warm)|what'?s?\s+(?:it\s+)?like\s+(?:outside|today|tomorrow)|should\s+i\s+(?:bring|wear|take\s+an?\s+umbrella)|do\s+i\s+need\s+(?:a\s+)?(?:jacket|umbrella|coat))\b", "weather", 0.9),
    (r"\b(temperature|forecast|climate|humidity|wind|rain|snow|sunny|cloudy|storm|thunder)\b", "weather", 0.85),

    # News
    (r"\b(what'?s?\s+(?:happening|going\s+on|in\s+the\s+news|new\s+today)|tell\s+me\s+(?:the\s+)?(?:news|headlines)|any\s+(?:news|updates|happening)|what\s+(?:are?\s+)?the\s+(?:latest|headlines))\b", "news", 0.9),

    # ── Mail / Email ────────────────────────────────────────────────────
    # Check / inbox  (highest priority — catch "check mail", "hek mail", "open inbox")
    (r"\b(check|read|open|show|get|fetch|load|view|hek|chek)\s+(?:my\s+|the\s+)?(?:last|latest|recent|newest)\s+(?:mail|email|message)\b", "mail_read", 0.97),
    (r"\b(check|read|open|show|get|fetch|load|view|hek|chek)\s+(?:the\s+)?(?:mail|email|message)\s+from\b", "mail_read", 0.97),
    (r"\b(what\s+(?:mail|email|emails|messages?)\s+(?:i\s+)?(?:received|got|have))\b", "mail_check", 0.96),
    (r"\b(check|read|open|show|get|fetch|load|view|hek|chek)\s+(?:my\s+)?(?:mail|inbox|emails?|messages?)\b", "mail_check", 0.95),
    (r"\b(what(?:'?s|\s+is)\s+(?:in\s+)?(?:my\s+)?(?:inbox|mail|email))\b", "mail_check", 0.95),
    (r"\b(any\s+(?:new\s+)?(?:mail|email|messages?))\b", "mail_check", 0.9),
    (r"\b(unread\s+(?:emails?|messages?|mail))\b", "mail_check", 0.9),
    (r"\b(check\s+gmail|open\s+gmail|gmail\s+inbox)\b", "gmail", 0.95),
    # Count
    (r"\b(how\s+many\s+(?:unread\s+)?(?:emails?|messages?|mails?))\b", "mail_count", 0.95),
    (r"\b((?:email|mail)\s+count|count\s+(?:my\s+)?(?:emails?|mails?))\b", "mail_count", 0.9),
    # Read a specific email
    (r"\b(read\s+email\s+\d+|open\s+email\s+\d+|show\s+email\s+\d+)\b", "mail_read", 0.97),
    (r"\b(read\s+(?:the\s+)?(?:email|mail|message)\s+from)\b", "mail_read", 0.95),
    (r"\b(open|read|show)\s+(?:that|this|it)\s+(?:mail|email|message)\b", "mail_read", 0.96),
    (r"\b(what\s+(?:does|did)\s+(?:the\s+)?(?:email|mail)\s+(?:from|say))\b", "mail_read", 0.9),
    # Answer to a staged draft with nothing staged: "send it", "confirm send the mail" (never a planner job)
    (r"^\s*(?:please\s+|ok(?:ay)?\s+|yes\s+|confirm\s+)*send\s+(?:it|this|that|the\s+(?:mail|email|message)|mail|email)(?:\s+now)?\s*[.!]?\s*$", "mail_send_pending", 0.99),
    # Send
    (r"\b(send\s+(?:an?\s+)?(?:email|mail|message)\s+to)\b", "mail_send", 0.97),
    (r"\b(compose\s+(?:and\s+send|an?\s+)?(?:email|mail)\s+to)\b", "mail_send", 0.95),
    (r"\b(email\s+[\w.+@\-]+@[\w.-]+\.\w+)\b", "mail_send", 0.93),
    # Reply
    (r"\b(reply\s+to\s+(?:the\s+)?(?:email|mail|message|last))\b", "mail_reply", 0.97),
    (r"\b(reply\s+(?:with|saying))\b", "mail_reply", 0.93),
    (r"\b(respond\s+to\s+(?:the\s+)?(?:email|mail|message))\b", "mail_reply", 0.93),
    # Forward
    (r"\b(forward\s+(?:the\s+)?(?:email|mail|message)\s+to)\b", "mail_forward", 0.95),
    (r"\b(forward\s+email\s+\d+\s+to)\b", "mail_forward", 0.97),
    # Search
    (r"\b(search\s+(?:my\s+)?(?:inbox|emails?|mail)\s+(?:for|about))\b", "mail_search", 0.95),
    (r"\b(find\s+(?:emails?|mails?)\s+(?:from|about|with|containing))\b", "mail_search", 0.93),
    (r"\b(look\s+for\s+(?:emails?|mails?)\s+(?:from|about|with))\b", "mail_search", 0.9),
    # Delete
    (r"\b(delete\s+(?:email|mail)\s+(?:\d+|from|the))\b", "mail_delete", 0.95),
    (r"\b(trash\s+(?:email|mail)\s+(?:\d+|the))\b", "mail_delete", 0.93),
    # Archive
    (r"\b(archive\s+(?:email|mail)\s+(?:\d+|the|from))\b", "mail_archive", 0.95),
    (r"\b(move\s+(?:email|mail)\s+to\s+archive)\b", "mail_archive", 0.9),
    # Mark as read
    (r"\b(mark\s+(?:email|mail|it)\s+(?:as\s+)?read)\b", "mail_mark_read", 0.93),
    # Draft
    (r"\b(save\s+(?:as\s+)?draft|draft\s+(?:an?\s+)?(?:email|mail))\b", "mail_draft", 0.93),
    # Sent
    (r"\b((?:show|check|view|list)\s+(?:my\s+)?(?:sent\s+(?:emails?|mails?|messages?)|sent\s+folder))\b", "mail_sent", 0.93),
    (r"\b(emails?\s+i\s+(?:sent|have\s+sent))\b", "mail_sent", 0.9),
    # Folders
    (r"\b((?:list|show|view)\s+(?:my\s+)?(?:mail\s+)?folders?)\b", "mail_folders", 0.9),
    (r"\b(what\s+(?:email|mail)\s+folders?\s+(?:do\s+i\s+have|are\s+there))\b", "mail_folders", 0.9),
    # Summarize inbox or specific email
    (r"\b(?:summarize|summary|overview|explain|brief)\b.*\b(?:emails?|mails?|inbox)\b|\b(?:emails?|mails?|inbox)\b.*\b(?:summarize|summary|overview|tldr|gist)\b", "mail_summarize", 0.96),
    # AI compose
    (r"\b(compose\s+(?:an?\s+)?(?:email|mail)|write\s+(?:an?\s+)?(?:email|mail)\s+to|draft\s+(?:an?\s+)?(?:email|mail)\s+to)\b", "mail_compose", 0.93),
    # ────────────────────────────────────────────────────────────────────

    # Translate (must come BEFORE daily_briefing to avoid "translate good morning" hijack)
    (r"\b(translate|translation|translate\s+this\s+to|say\s+it\s+in|in\s+(?:spanish|french|hindi|german|japanese|chinese|korean|arabic|portuguese|italian|russian))\b", "translate", 0.9),

    # Reminders (only "remind me" patterns — "remember that" goes to memory_system)
    (r"\b(remind\s+me|set\s+(?:a\s+)?reminder|schedule\s+(?:a\s+)?reminder)\b", "remind_me", 0.9),
    (r"\b(add|put|include|buy|get).{0,40}\b(to (?:my )?(?:list|todo|to do|shopping list))\b", "todo_list", 0.9),
    (r"\b(remove|delete|take off|cross off).{0,40}\b(from (?:my )?(?:list|todo|to do|shopping list))\b", "todo_list", 0.9),
    (r"\b(list|show|read).{0,20}\b(my )?(list|todo|to do|shopping (?:list)?)\b", "todo_list", 0.9),
    (r"\b(clear|empty).{0,20}\b(my )?(list|todo|to do|shopping (?:list)?)\b", "todo_list", 0.9),
    (r"\b(list|show|display|what|any|my)\s+(?:are\s+)?(?:my\s+)?(?:pending\s+)?reminders?\b", "list_reminders", 0.9),

    # Notifications
    (r"\b(notify\s+me|alert\s+me|give\s+me\s+(?:a\s+)?(?:notification|alert)|send\s+(?:me\s+)?(?:a\s+)?(?:notification|alert)|ping\s+me)\b", "notification", 0.9),

    # PDF
    (r"\b(read|open|summarize|analyz|extract|scan|review)\s+(?:this\s+)?(?:the\s+)?pdf\b", "pdf", 0.9),
    (r"\b(pdf|portable\s+document)\b.*\b(read|open|summarize|analyz|extract|what\s+does)\b", "pdf", 0.85),
    (r"\bwhat\s+does\s+(?:this|the)\s+(?:pdf|document|file)\s+say\b", "pdf", 0.95),

    # Clipboard
    (r"\b(clipboard|clip\s+history|what\s+(?:did\s+)?i\s+copy|copy\s+(?:this|that|to|it|the\s+result)|paste\s+(?:from|that|this|it|the\s+result|the\s+output)|search\s+clipboard|clear\s+clipboard)\b", "clipboard_mgr", 0.85),

    # Dev Assistant — Job LAUNCH / OPEN (MUST be checked BEFORE dev_build to prevent wrong routing)
    # These patterns cover: 'run/open/launch/show the app/project/calendar I built'
    (r"\bcan\s+you\s+(?:please\s+)?(?:run|open|launch|show|start|execute|preview)\s+(?:that|the|it|this)(?!\s+(?:screen\s*shots?|screenshots?|pictures?|images?|photos?|pics?|files?|documents?|docs?|folders?|directory|links?|pages?|tabs?|windows?|videos?|pdfs?|mails?|emails?|messages?|chats?|notes?|code|text|downloads?|captures?|snapshots?))\s*(?:app(?:lication)?|project|cal(?:e?nd[ae]r)?|thing|one)?\b", "job_open", 0.97),
    (r"\b(?:run|open|launch|show|start)\s+(?:that|the|it)\s+(?:app(?:lication)?|project|cal(?:e?nd[ae]r)?|website|thing)\b", "job_open", 0.97),
    (r"\b(?:run|open|start|launch|show|execute|preview)\s+(?:the\s+)?(?:built|created|generated|finished|completed)\s+(?:app(?:lication)?|project|website|cal(?:e?nd[ae]r)?)\b", "job_open", 0.97),
    (r"\b(?:run|open|launch|show)\s+(?:the\s+)?(?:app(?:lication)?|project|cal(?:e?nd[ae]r)?)\s+(?:in\s+(?:browser|edge|chrome|firefox)|for\s+me|now|please)?\b", "job_open", 0.96),
    (r"\b(?:can\s+(?:you\s+)?)?(?:run|start|open|launch)\s+(?:the\s+)?(?:opened|existing|last|previous)\s+(?:project|app(?:lication)?|build|workspace)\b", "job_open", 0.96),
    (r"\b(?:open|launch|show|run|start)\s+(?:it|that|this)(?!\s+(?:screen\s*shots?|screenshots?|pictures?|images?|photos?|pics?|files?|documents?|docs?|folders?|directory|links?|pages?|tabs?|windows?|videos?|pdfs?|mails?|emails?|messages?|chats?|notes?|code|text|downloads?|captures?|snapshots?))\s+(?:in\s+(?:browser|the\s+browser|edge|chrome|firefox))?\b", "job_open", 0.95),
    # Existing patterns kept:
    (r"\b(open\s+(?:the\s+)?(?:project|workspace|in\s+vscode|in\s+code)|launch\s+(?:the\s+)?(?:project|app|application))\b", "job_open", 0.95),
    (r"\b(run|start|execute|show|preview)\s+(?:me\s+)?(?:the\s+)?(?:that\s+)?(?:built|created|generated|opened|app(?:lication)?|project|cal[l]*[ea]nd[ea]r)\s*(?:app(?:lication)?|project|for\s+me)?\b", "job_open", 0.94),
    (r"\b(run|start|open|launch|show)\s+(?:that|it|the\s+app|the\s+project|the\s+calendar|that\s+app)(?!\s+(?:screen\s*shots?|screenshots?|pictures?|images?|photos?|pics?|files?|documents?|docs?|folders?|directory|links?|pages?|tabs?|windows?|videos?|pdfs?|mails?|emails?|messages?|chats?|notes?|code|text|downloads?|captures?|snapshots?))\b", "job_open", 0.94),
    (r"\bcan\s+you\s+(?:run|start|open|launch|show)\s+(?:that|the)\s+(?:app|project|cal[l]*[ea]nd[ea]r)\b", "job_open", 0.94),
    # 'can you start running/opening the X that you built/created/made/generated now'
    (r"\bcan\s+you\s+(?:please\s+)?(?:start\s+)?(?:running|opening|launching|showing)\s+(?:the\s+)?(?:\w+\s+){0,6}(?:app(?:lication)?|project|cal(?:e?nd[ae]r)?|website)\b", "job_open", 0.97),
    (r"\b(?:start\s+)?(?:run|open|launch|show)\s+(?:the\s+)?(?:\w+\s+){1,8}(?:app(?:lication)?|project|cal(?:e?nd[ae]r)?|website)\b", "job_open", 0.98),
    (r"\b(?:start\s+)?(?:running|opening|launching)\s+(?:the\s+)?(?:(?:\w+\s+){0,5})(?:app(?:lication)?|project|cal(?:e?nd[ae]r)?)\s+(?:that\s+(?:you|i)\s+(?:build|built|created|made|generated)|now|please)\b", "job_open", 0.97),

    # Contextual follow-ups after a build: "to see time/clock", "to see it", "to view it"
    # Users say this after building a clock app, calendar, etc. to mean "open/run it"
    (r"\bto\s+(?:see|view|check|use|run|try)\s+(?:the\s+)?(?:time|clock|timer|calendar|app|result|it|output)\b", "job_open", 0.93),
    (r"\b(?:i\s+)?want\s+to\s+(?:see|view|check|use|try)\s+(?:the\s+)?(?:time|clock|timer|calendar|it|that)\b", "job_open", 0.93),

    # Dev Assistant Autonomous Build & Control
    (r"\b(?:can you\s+|could you\s+|please\s+)?(build|create|make|code|develop|generate)\b.*\b(project|web\s*app|application|website|cal[l]*[ea]nd[ea]r|portal|service)\b", "dev_build", 0.96),
    (r"\b(?:can you\s+|could you\s+|please\s+)?(build|create|make|code|develop)\s+(?:me\s+)?(?:a\s+)?(?:an\s+)?(?:modern\s+|interactive\s+|full\s+)?(?:app|application|website|web\s*app|cal[l]*[ea]nd[ea]r|system|tool)\b", "dev_build", 0.96),

    # Dev Assistant - Debug and Fix
    (r"\b(?:fix|debug|repair|solve|resolve)\s+(?:the\s+)?(?:issues?|bugs?|errors?|problems?)\s+(?:in\s+)?(?:that\s+)?(?:the\s+)?(?:app|project|application|build)\b", "job_fix", 0.96),
    (r"\b(?:the\s+)?(?:app|project|application|build)\s+(?:is\s+not\s+working|is\s+broken|has\s+bugs|failed|crashed|is\s+failing)\b", "job_fix", 0.96),
    (r"\b(?:app\s+)?not\s+(?:working|created|functioning|visible).*?(?:fix|resolve|debug)\b", "job_fix", 0.95),

    # Code Generation (generate/write code) - MUST come BEFORE local_code_search
    # Only match explicit code generation requests, NOT searches
    (r"\b(tell|give|show|write|generate|create|get)\s+(?:me\s+)?(?:a\s+)?(?:the\s+)?(?:an?\s+)?(?:python|java|javascript|js|c\+\+|cpp|html|css|sql|ruby|go|rust|swift|kotlin)\s+(?:code|script|program|implementation|algorithm|function|class)\b", "code_gen", 0.95),
    (r"\b(tell|give|show|write|generate|create|get)\s+(?:me\s+)?(?:a\s+)?(?:the\s+)?(?:binary\s+search|sorting|linked\s+list|tree|graph|queue|stack|hash\s+map|array|matrix|fibonacci|factorial|palindrome)\s+(?:code|script|program|implementation|algorithm|function|class)\b", "code_gen", 0.95),
    (r"\b(python|java|javascript|js|c\+\+|cpp|html|css|sql)\s+(?:code|script|program|implementation)\s+(?:for|of|to)\s+(?:a\s+)?\w+\b", "code_gen", 0.9),
    (r"\b(generate|write|create)\s+(?:me\s+)?(?:a\s+)?(?:full\s+)?(?:code|script|program)\s+(?:for|of|to)\s+(?:a\s+)?\w+\b", "code_gen", 0.85),
    (r"\b(create|make|build|generate|design|write)\b.*\b(page|form|interface|component|template|dashboard|screen)\b", "code_gen", 0.95),

    # Local code search (must come AFTER code_gen to prefer code generation)
    # Only match code/project/repository searches, NOT general file searches
    (r"\b(search\s+(?:my\s+|the\s+|this\s+)?(?:code|codebase|project|repository|source|implementation)|find\s+(?:in|within|through)\s+(?:my\s+|the\s+|this\s+)?(?:code|project|codebase|source)|code\s+search|search\s+code|local\s+code\s+search|find\s+function|find\s+class)\b", "local_code_search", 0.9),

    # Summarize (URL rule must run before generic search/code triggers; leave "summarize [this] page" for browser_extract)
    (r"\b(?:summariz(?:e|ed|ing|ation)?|summary|tldr|tl;dr)\b.*https?://\S+", "summarize", 0.98),
    (r"\b(summariz(?:e|ed|ing|ation)?|summary|brief|overview|tldr|tl;dr|condense|shorten|abbreviate)\b(?!\s+(?:this\s+|the\s+)?page\b)", "summarize", 0.85),

    # Awareness
    (r"\b(who\s+am\s+i|who\s+are\s+you|what\s+are\s+you|tell\s+me\s+about\s+yourself|your\s+name|describe\s+yourself|what\s+can\s+you\s+do|your\s+(?:stats|capabilities|abilities|features))\b", "awareness", 0.95),
    # Awareness: limitations ("what can't you do")
    (r"\b(what\s+can'?t\s+you\s+do|what\s+cannot\s+you\s+do|your\s+limitations?|what\s+are\s+your\s+limits?)\b", "awareness", 0.95),
    # Awareness: sub-agents
    (r"\b(sub[- ]?agents?|your\s+agents?|your\s+team|who\s+works\s+for\s+you|your\s+helpers|what\s+agents)\b", "awareness", 0.95),
    # Awareness: modes
    (r"\b(your\s+modes?|available\s+modes?|what\s+modes|which\s+modes|all\s+modes|mode\s+list)\b", "awareness", 0.95),
    # Awareness: architecture / sub-systems
    (r"\b(how\s+(?:do|are)\s+you\s+(?:work|function|built)|your\s+architecture|your\s+systems?|system\s+overview|what\s+systems)\b", "awareness", 0.95),

    # Memory system (must come BEFORE remind_me for "remember that/this/when")
    (r"\b(remember\s+(?:that|this|when)|keep\s+in\s+mind|don'?t\s+forget|what\s+do\s+you\s+remember|what\s+have\s+you\s+learned|memory\s+(?:stats|status)|how\s+much\s+(?:do\s+you\s+)?remember|recent\s+conversations?|what\s+did\s+we\s+talk\s+about|conversation\s+history|search\s+memory|popular\s+topics?)\b", "memory_system", 0.9),

    # Wiki
    (r"\b(wikipedia|wiki\s+(?:search|lookup|page)|look\s+up\s+(?:on\s+)?wiki|search\s+(?:on\s+)?wikipedia|wiki\s+article)\b", "wiki", 0.9),

    # Jokes
    (r"\b(tell\s+(?:me\s+)?(?:a\s+)?joke|make\s+me\s+laugh|say\s+something\s+funny|got\s+(?:any\s+)?jokes?|i'?m\s+(?:bored|sad)|cheer\s+me\s+up|humor\s+me|be\s+funny|comedy|pun(?:chline)?)\b", "jokes", 0.9),

    # Quotes
    (r"\b(quote\s+(?:of\s+the\s+day|me|inspire)|inspire\s+me|motivate\s+me|give\s+me\s+(?:a\s+)?(?:motivational|inspirational|wise)\s+quote|some\s+(?:wisdom|inspiration|motivation)|what'?s?\s+(?:a\s+)?(?:good|nice|great)\s+(?:quote|saying))\b", "quotes", 0.9),

    # Password
    (r"\b(generate|create|make|new|random|strong|secure|need)\s+(?:a\s+)?(?:new\s+)?password\b", "password", 0.9),
    (r"\b(password\s+(?:generator|generator|strength|check|evaluate|secure|strong|safe))\b", "password", 0.9),
    (r"\bhow\s+(?:strong|secure|safe)\s+(?:is|is\s+my)\s+(?:the\s+)?(?:password|pass(?:word)?)\b", "password", 0.9),
    (r"\b(generate|create|make)\s+(?:a\s+)?passphrase\b", "password", 0.9),

    # QR Code
    (r"\b(qr\s*code|qrcode|generate\s+qr|create\s+qr|make\s+qr|qr\s+(?:for|of|with))\b", "qr_code", 0.9),

    # Dictionary
    (r"\b(define|definition\s+of|meaning\s+of|what\s+(?:does|is)\s+(?:the\s+)?(?:word\s+)?\w+\s+mean|dictionary|lookup\s+(?:a\s+)?word|synonym|antonym|spell|how\s+do\s+you\s+spell)\b", "dictionary", 0.85),

    # Facts
    (r"\b(tell\s+me\s+(?:a\s+)?(?:fun\s+)?fact|random\s+fact|did\s+you\s+know|interesting\s+fact|fun\s+fact|learn\s+something\s+new|fact\s+of\s+the\s+day|trivia|i'?m\s+curious|blow\s+my\s+mind)\b", "facts", 0.9),

    # Pomodoro
    (r"\b(pomodoro|focus\s+(?:timer|session|mode|time)|start\s+(?:focusing|focus|work\s+session)|break\s+timer|work\s+(?:timer|session|break))\b", "pomodoro", 0.9),

    # IP Lookup
    (r"\b(what(?:'?s|\s+is)\s+my\s+(?:public\s+)?ip|my\s+ip\s+address|ip\s+(?:address|info|lookup|location|address)|lookup\s+(?:an?\s+)?ip|find\s+(?:my\s+)?ip|where\s+(?:am\s+i|is\s+my\s+ip))\b", "ip_lookup", 0.9),

    # Text Tools
    (r"\b(word\s+count|character\s+count|count\s+(?:the\s+)?(?:words?|chars?|characters?|letters?)|how\s+many\s+(?:words?|characters?|letters?))\b", "text_tools", 0.9),

    # **NEW: Run/Execute CMD commands** - intercept before app_op "open" pattern
    (r"\b(run|execute)\s+(?:command|cmd|terminal)\b", "run_command", 0.97),

    # Mobile control mode: start/stop the phone gateway, show a pairing code. Before the web UI / app_op "open" patterns.
    (r"\b(?:mobile|phone)\s+(?:control\s+)?mode\b"
     r"|\b(?:start|enable|activate|turn\s+on|launch|open|stop|disable|turn\s+off|close|exit|quit|end)\s+(?:the\s+|my\s+)?"
     r"(?:mobile|phone)\s+(?:control|access|gateway|remote)\b"
     r"|\b(?:connect|pair|link)\s+(?:to\s+)?(?:my\s+|the\s+|a\s+|new\s+)?(?:phone|mobile)\b"
     r"|\b(?:mobile|phone)\s+(?:pairing|pair)\s+code\b|\bpairing\s+code\b"
     r"|\bcontrol\s+(?:the\s+|my\s+)?(?:pc|computer|laptop)\s+(?:from|with|using|via)\s+(?:my\s+)?(?:phone|mobile)\b"
     r"|\bmobile\s+(?:status|devices?)\b", "mobile_mode", 0.98),

    # **NEW: Web UI Activation** - MUST come before app_op "open" pattern
    (r"\b(open|start|activate|launch|show)\s+(?:the\s+|my\s+)?(?:web\s*(?:ui|dashboard|mode|interface)|ui\s+mode|"
     r"(?:flexie\s+)?dashboard)\b(?!\s+(?:file|report|image|picture|png|html|pdf))", "open_web_ui", 0.97),
    # Closing the web dashboard stops its bridge (it is not an app window to look for)
    (r"\b(?:close|stop|exit|quit|shut\s*down|turn\s+off|kill)\s+(?:the\s+)?(?:web\s*ui|web\s+dashboard|dashboard|web\s+interface|web\s+bridge)\b", "close_web_ui", 0.98),

    # Hash / Encoder
    (r"\b(reverse\s+(?:this|that|text|it|the\s+text)|make\s+(?:it|this|text)\s+(?:all\s+)?uppercase|make\s+(?:it|this|text)\s+(?:all\s+)?lowercase|title\s+case|sentence\s+case|snake\s+case|camel\s+case|kebab\s+case)\b", "text_tools", 0.9),
    (r"\b(remove\s+duplicates?|sort\s+(?:the\s+)?lines?|slugify|wrap\s+text|extract\s+(?:all\s+)?(?:emails?|urls?|links?|numbers?))\b", "text_tools", 0.9),
    (r"\b(text\s+(?:tools?|utilities?|processor|manipulator|editor))\b", "text_tools", 0.85),

    # Hash / Encoder
    (r"\b(md5|sha[-\s]?(?:1|256|512)|hash\s+(?:this|it|text|the\s+text))\b", "hash_encoder", 0.9),
    (r"\b(base64\s+(?:encode|decode)|hex\s+(?:encode|decode)|binary\s+(?:encode|decode)|morse\s+(?:code|encode))\b", "hash_encoder", 0.9),
    (r"\b(encode|decode)\s+(?:this|that|text|it)\b", "hash_encoder", 0.85),
    (r"\b(encoder|decoder|encoding|decoding)\b", "hash_encoder", 0.8),

    # JSON
    (r"\b(format|pretty|beautify|minify|compact|validate|check|parse)\s+(?:my\s+)?(?:this\s+)?(?:the\s+)?json\b", "json_fmt", 0.9),
    (r"\bjson\s+(?:format|pretty|validate|info|keys?|flatten|minify|parse|lint|tool)\b", "json_fmt", 0.9),
    (r"\b(what|tell\s+me)\s+(?:is\s+)?(?:wrong\s+with|about|are\s+the\s+keys?\s+in)\s+(?:this\s+)?json\b", "json_fmt", 0.85),

    # Color
    (r"\b(color|colour)\s+(?:info|of|meaning|lookup|for|name|hex|rgb|hsl)\b", "color_info", 0.85),
    (r"\b(random\s+(?:color|colour)|complementary\s+(?:color|colour)|hex\s+to|what\s+color)\b", "color_info", 0.9),
    (r"\bwhat\s+(?:is\s+the\s+)?(?:color|colour)\s+(?:of|for|name)\b", "color_info", 0.85),

    # Lorem Ipsum
    (r"\b(lorem\s+ipsum|generate\s+(?:some\s+)?(?:lorem|placeholder|dummy|sample|fake|filler)\s+text|need\s+(?:some\s+)?(?:lorem|placeholder|dummy|sample)\s+text)\b", "lorem", 0.9),

    # UUID
    (r"\b(generate|create|make|new|need)\s+(?:a\s+)?(?:new\s+)?uuid\b", "uuid", 0.9),
    (r"\b(uuid\s+(?:generator|v[145]|valid|check|timestamp|batch))\b", "uuid", 0.9),
    (r"\b(generate|create)\s+(?:a\s+)?batch\s+(?:of\s+)?(?:uuid|uuids)\b", "uuid", 0.9),

    # Tip Calculator
    (r"\b(calculate|compute|figure\s+out|what\s+is)\s+(?:the\s+)?(?:tip|gratuity)\b", "tip_calc", 0.9),
    (r"\b(split|divide|share)\s+(?:the\s+)?(?:bill|check|tab|meal)\b", "tip_calc", 0.9),
    (r"\bhow\s+much\s+(?:should\s+i\s+)?(?:tip|leave|give)\b", "tip_calc", 0.9),
    (r"\b(tip\s+calculator|bill\s+splitter|how\s+much\s+per\s+person)\b", "tip_calc", 0.9),

    # Body Metrics
    (r"\b(calculate|compute|what\s+is|figure\s+out)\s+(?:my\s+)?(?:bmi|bmr|body\s+mass\s+index|basal\s+metabolic)\b", "body_metrics", 0.9),
    (r"\b(am\s+i\s+(?:overweight|underweight|healthy|obese|normal)|my\s+(?:bmi|weight|body\s+mass))\b", "body_metrics", 0.9),
    (r"\b(ideal\s+weight|how\s+(?:much\s+should|i\s+should)\s+(?:i\s+)?weigh|calories?\s+(?:burned?|burning?|do\s+i\s+burn))\b", "body_metrics", 0.9),
    (r"\bbody\s+(?:mass|metrics|fat|weight|index)\b", "body_metrics", 0.85),

    # Age Calculator
    (r"\b(how\s+old\s+(?:am\s+i|is\s+(?:he|she|they|it|my))|calculate\s+(?:my|his|her|their)\s+age)\b", "age_calc", 0.9),
    (r"\b(what\s+(?:is\s+)?(?:my|his|her|their)\s+zodiac|star\s+sign|horoscope)\b", "age_calc", 0.9),
    (r"\b(days?\s+between|date\s+(?:difference|diff)|how\s+many\s+days?\s+(?:until|between|from))\b", "age_calc", 0.9),
    (r"\b(next\s+birthday|add\s+\d+\s+days|subtract\s+\d+\s+days)\b", "age_calc", 0.9),
    (r"\bwhen\s+(?:is|was)\s+(?:my|his|her|their)\s+birthday\b", "age_calc", 0.85),

    # Image Generation
    (r"\b(draw|design|create|generate|make|produce)\s+(?:me\s+)?(?:an?\s+)?(?:image|picture|photo|pic|artwork|illustration|drawing)\b", "image_gen", 0.9),
    (r"\b(image|picture|photo|pic|artwork)\s+(?:of|showing|with|featuring|depicting)\b", "image_gen", 0.85),
    (r"\b(can\s+you\s+)?(?:draw|design|create|generate|make)\s+(?:me\s+)?(?:a\s+)?(?:picture|image|artwork)\b", "image_gen", 0.9),

    # Notification
    (r"\b(notify|alert|remind|ping|buzz|nudge)\s+me\s+(?:at|on|in|about|to|when|if)\b", "notification", 0.85),

    # Code Generation (generate/write code and save) - MUST come before research
    (r"\b(tell|give|show|write|generate|create|get|find|write)\s+(?:me\s+)?(?:a\s+)?(?:the\s+)?(?:an?\s+)?(?:python|java|javascript|js|c\+\+|cpp|html|css|sql|ruby|go|rust|swift|kotlin)\s+(?:code|script|program|implementation|algorithm|function|class)\b", "code_gen", 0.95),
    (r"\b(tell|give|show|write|generate|create|get|find)\s+(?:me\s+)?(?:a\s+)?(?:the\s+)?(?:binary\s+search|sorting|linked\s+list|tree|graph|queue|stack|hash\s+map|array|matrix|fibonacci|factorial|palindrome)\s+(?:code|script|program|implementation|algorithm|function|class)\b", "code_gen", 0.95),
    (r"\b(code|script|program|implementation)\s+(?:for|of|to)\s+(?:a\s+)?(?:binary\s+search|sorting|linked\s+list|tree|graph|queue|stack|hash\s+map|array|matrix)\b", "code_gen", 0.9),
    (r"\b(python|java|javascript|js|c\+\+|cpp|html|css|sql)\s+(?:code|script|program|implementation)\s+(?:for|of|to)\s+(?:a\s+)?\w+\b", "code_gen", 0.9),
    (r"\b(generate|write|create|get)\s+(?:me\s+)?(?:a\s+)?(?:full\s+)?(?:code|script|program)\s+(?:for|of|to)\s+(?:a\s+)?\w+\b", "code_gen", 0.85),

    # Research (search web and summarize) - MUST come before file_save
    (r"\b(what\s+is|what\s+are|how\s+(?:does|do|is|are|to|can)|why\s+(?:does|do|is|are|can)|where\s+(?:is|are|do|does)|when\s+(?:is|are|do|does)|who\s+(?:is|are|do|does))\s+.+\s+(?:and\s+)?(?:save|export|write)\b", "research", 0.9),
    (r"\b(research|look\s+up|find\s+out|google|search\s+(?:the\s+)?(?:web|internet|online|for))\s+.+\b", "research", 0.85),
    (r"\b(explain|describe|tell\s+me\s+about|what\s+(?:is|are|do|does|can|will|should))\s+.+\s+(?:and\s+)?(?:save|export|write)\b", "research", 0.9),

    # Automation
    (r"\b(schedule|automate|run\s+(?:daily|hourly|every)|set\s+automation|cron|repeat\s+(?:daily|hourly))\b", "automation", 0.9),
    (r"\b(list|show|remove|delete|cancel)\s+(?:my\s+)?(?:automations?|scheduled\s+(?:jobs?|tasks?))\b", "automation", 0.9),

    # File Save (save result/output to file)
    (r"\b(save\s+(?:the\s+)?(?:result|output|content|information|data|answer|response|explanation)\s+(?:to|in|into|on|at)\s+(?:a\s+)?(?:file\s+)?(?:in\s+)?(?:the\s+)?(?:downloads?|desktop|documents?|folder|path))\b", "file_save", 0.9),
    (r"\b(save\s+(?:it|this|that|the\s+answer|the\s+result)\s+(?:to|in|into)\s+(?:a\s+)?(?:file\s+)?(?:in\s+)?(?:the\s+)?(?:downloads?|desktop|documents?))\b", "file_save", 0.9),
    (r"\b(write\s+(?:the\s+)?(?:result|output|content|answer)\s+(?:to|into)\s+(?:a\s+)?file\s+(?:in\s+)?(?:the\s+)?(?:downloads?|desktop|documents?))\b", "file_save", 0.9),
    (r"\b(export\s+(?:the\s+)?(?:result|output|answer)\s+(?:to|as)\s+(?:a\s+)?(?:file\s+)?(?:in\s+)?(?:the\s+)?(?:downloads?|desktop|documents?))\b", "file_save", 0.9),

    # Build Jobs (control & status)
    (r"\b(?:can you\s+|could you\s+|please\s+)?(build|create|make|code|develop|generate)\b.*\b(project|web\s*app|application|website|cal[le]nder|dashboard|portfolio|portal|service)\b", "build_project", 0.96),
    (r"\b(?:can you\s+|could you\s+|please\s+)?(build|create|make|code|develop)\s+(?:me\s+)?(?:a\s+)?(?:an\s+)?(?:modern\s+|interactive\s+|full\s+)?(?:app|application|website|web\s*app|cal[le]nder|system|tool)\b", "build_project", 0.96),
    (r"\b(build\s+(?:a\s+)?project|create\s+(?:a\s+)?project|start\s+(?:a\s+)?project|code\s+(?:a\s+)?project|autonomous\s+build|build\s+(?:an?\s+)?(?:web\s+)?app)\b", "build_project", 0.95),
    (r"\b(job\s+status|build\s+status|how\s+is\s+(?:the\s+)?(?:build|project|task)|status\s+of\s+(?:the\s+)?build)\b", "job_status", 0.95),
    (r"\b(pause\s+(?:the\s+)?(?:build|job|project|task))\b", "job_pause", 0.95),
    (r"\b(resume\s+(?:the\s+)?(?:build|job|project|task|app\s+building\s+task)|continue\s+(?:the\s+)?(?:build|task)|fix\s+(?:the\s+)?(?:build|tests?|code|that)|retry\s+(?:the\s+)?build|heal\s+(?:the\s+)?build)\b", "job_resume", 0.95),
    (r"\b(cancel\s+(?:the\s+)?(?:build|job|project|task)|stop\s+(?:the\s+)?(?:build|job))\b", "job_cancel", 0.95),
    (r"\b(undo\s+(?:the\s+)?(?:last\s+)?(?:build\s+)?phase|rollback\s+(?:last\s+)?phase)\b", "job_undo", 0.95),
    (r"\b(open\s+(?:the\s+)?(?:project|workspace|in\s+vscode|in\s+code)|launch\s+(?:the\s+)?(?:project|app|application))\b", "job_open", 0.95),
]


_MAX_ROUTE_CHARS = 400
from core.self_model import SELF_QUESTION_REGEX  # noqa: E402

# Bare question words that only mean 'calculate' when the sentence actually has a number.
_CALC_WEAK = frozenset({"what is", "what's", "add", "math", "solve", "figure out", "percentage"})
_NL_COMPILED = None  # filled below, after NL_OVERRIDES is defined
_TYPO_KEYS: list = []
_TYPO_MAXLEN = 0


@lru_cache(maxsize=4096)
def _correct_word(w: str) -> str:
    if w in TYPO_MAP:
        return TYPO_MAP[w]
    if len(w) < 5 or len(w) > _TYPO_MAXLEN * 1.3 + 1:  # short real words ("that") must never be fuzzed
        return w
    close = get_close_matches(w, _TYPO_KEYS, n=1, cutoff=0.85)
    return TYPO_MAP[close[0]] if close else w


# Commands about the tab/page the user is looking at ("read this page", "click sign in on this page",
# "list my tabs") go through the Flexie browser extension. They must name the tab or page, so they never
# collide with Flexie's own browser commands ("summarize page", "click on login", "new tab").
from core.handlers.tab import _LIST_TABS  # noqa: E402
from core.handlers.tab import ACTIVE_TAB as _ACTIVE_TAB  # noqa: E402
from core.handlers.tab import SCOPE as _TAB_SCOPE  # noqa: E402

_TAB_VERBS = (r"(?:read|summari[sz]e|explain|click|type|enter|write|fill|scroll|find|search\s+for|look\s+for|highlight|"
              r"press|submit|send|extract|get|list|show|tell\s+me|what|go\s+to|navigate|open|visit|load|sum\s+up|give\s+me)")
_TAB_OVERRIDE = (r"\b" + _TAB_VERBS + r"\b.*\b(?:" + _TAB_SCOPE + r")\b"
                 + r"|^\s*(?:on|in|at)\s+(?:" + _TAB_SCOPE + r")\s*,\s*" + _TAB_VERBS + r"\b"
                 + "|" + _LIST_TABS.pattern + "|" + _ACTIVE_TAB)
assert "||" not in _TAB_OVERRIDE and not _TAB_OVERRIDE.endswith("|")   # an empty alternative matches EVERYTHING
NL_OVERRIDES.insert(0, (_TAB_OVERRIDE, "browser_tab", 0.98))

# Follow-ups about the conversation / previous results are answered from the conversation, not by a NEW web search or browser launch.
for _pat in (
    r"\bwhat\s+(?:did|have|do)\s+(?:you|u)\s+(?:get|got|find|found|see|learn|learned|searched?)\b",
    r"\b(?:i|we)\s+(?:asked|told|said|wanted|meant)\b.*\b(?:but|why|what|not)\b",
    r"\bwhat\s+we\s+(?:are\s+)?talk",
    r"^\s*(?:in\s+)?which\s+(?:chrome|browser|tab|window)\b[?\s]*$",
):
    NL_OVERRIDES.insert(0, (_pat, "conversational", 0.9))
# "what song is this / which song is playing / the song name you are playing now" asks about the player: never a search for the sentence.
NL_OVERRIDES.insert(0, (r"^(?!.*\b(?:play|search|find|watch|download|open)\b)(?:\b(?:what|which)\b.*\b(?:song|music|track|video)\b.*\b(?:playing|is\s+this|this\s+is|now)\b|\bnow\s+playing\b|\bsong\s+name\b)", "youtube", 0.97))
# "close u tube" / "close the youtube tab" closes the tab Flexie opened, not an app called "u tube"
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?close\s+(?:the\s+)?(?:(?:u\s*tube|you\s*tube|yt)(?:\s+tab)?|youtube\s+tab)\W*$", "youtube", 0.97))
# "close the song / end the music" means stop it; "play in full screen" / "full screen" is a player control, not "play <something>"
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:close|kill|end|turn\s+off|switch\s+off|shut)\s+(?:down\s+)?(?:the\s+|this\s+|that\s+)?(?:song|music|video|track)\W*$", "youtube", 0.97))
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:(?:play|put|make|go|show)\s+(?:it\s+|this\s+|the\s+video\s+)?(?:i+n|on|to)\s+|go\s+)?full\s*screen\W*$|^\s*(?:play|put|make)\s+(?:it\s+)?(?:i+n|on)\s+full\s*screen\W*$", "youtube", 0.97))
# "what u send / what did you send / what i sent" asks about SENT mail, not the inbox
NL_OVERRIDES.insert(0, (r"\bwhat\s+(?:did\s+)?(?:you|u|i|we)\s+(?:send|sent)\b", "mail_sent", 0.95))
# "remain me after 10 min ..." is a common speech/typing slip for "remind me"
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:remain|remaind|remine|remnd|remaid)\s+me\s+(?:in|after|at|to|about|on|tomorrow|tonight)\b", "remind_me", 0.92))

# Questions about Flexie itself are answered from live state (core/self_model.py), never by the LLM.
NL_OVERRIDES.insert(0, (SELF_QUESTION_REGEX, "awareness", 0.97))
# Delegating coding to an external agent / opening web chat apps. These go FIRST so that
# "ask claude code to build a todo app" is not swallowed by the generic dev_build rules.
_CODING_AGENT_NAME = r"(?:claude\s*code|antigravity(?:\s+(?:cli|agent))?|agy|open\s*code|gemini\s*cli|codex)"
_CODING_VERB = r"(?:ask|tell|have|let|get|use|make|run|launch|start)"
NL_OVERRIDES.insert(0, (r"\b(?:what(?:'s| is)\s+the\s+status\s+of|how(?:'s| is)|status\s+of|check\s+on)\s+(?:the\s+)?"
                        rf"(?:coding\s+agent|{_CODING_AGENT_NAME})\b|\b(?:coding\s+agent|{_CODING_AGENT_NAME})\s+"
                        r"(?:status|progress)\b", "coding_agent", 0.99))
NL_OVERRIDES.insert(0, (rf"^\s*(?:please\s+)?(?:cancel|stop|abort|kill)\s+(?:the\s+)?(?:coding\s+agent|{_CODING_AGENT_NAME})\b",
                        "coding_agent", 0.99))
NL_OVERRIDES.insert(0, (rf"^\s*(?:please\s+)?(?:delegate|hand(?:\s+over)?|send|give|pass)\s+.+?\s+to\s+(?:the\s+)?"
                        rf"(?:{_CODING_AGENT_NAME}|(?:coding|code)\s+agent)\b", "coding_agent", 0.99))
NL_OVERRIDES.insert(0, (rf"^\s*(?:please\s+)?{_CODING_VERB}\s+(?:the\s+)?(?:{_CODING_AGENT_NAME}|(?:coding|code)\s+agent)\b"
                        r"(?!\s*$)", "coding_agent", 0.99))
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:ask|tell|have|let|get)\s+(?:the\s+)?(?:claude|gemini)\s+to\s+"
                        r"(?:build|create|make|write|code|fix|refactor|implement|add|debug|develop|generate|scaffold)\b",
                        "coding_agent", 0.99))
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:open|launch|start|go\s+to|show)\s+(?:the\s+)?(?:chat\s?gpt|openai\s+chat|"
                        r"claude(?:\s+(?:chat|web|website|ai|app))?|gemini(?:\s+(?:chat|web|website|app))?)\b"
                        r"(?!\s*(?:code|cli))", "chat_app", 0.98))
# Loose phrasings the paraphrase eval (evals/paraphrase_run.py) found the router confidently getting wrong.
# All map to intents the agent gate treats as fuzzy, so the agent can rewrite them into an exact command.
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:get\s+rid\s+of|shut\s+down|kill|quit)\s+(?:the\s+)?(?:chrome|edge|firefox|notepad|spotify|vlc|word|excel|vs\s?code|browser)\s*$", "app_op", 0.85))
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:make|write|create|give)\s+(?:me\s+)?(?:a|an)\s+(?:\w+\s+)?(?:python|javascript|bash|powershell|node|java)\s+(?:script|program|function|snippet)\b", "code_gen", 0.9))
NL_OVERRIDES.insert(0, (r"\bwhat\s+(?:did|have)\s+i\s+(?:tell|told|say|said|ask|asked)\s+(?:you\s+)?(?:about|regarding)\b", "memory_search", 0.9))
# "shut down the pc" is the computer, not Flexie (the danger gate still asks before it happens).
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:shut\s*down|power\s*off|turn\s*off)\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|system|machine)\s*$", "power", 0.97))
# A website address is a page to open in the browser, not an application name.
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:open|go\s+to|visit|navigate\s+to|take\s+me\s+to|browse\s+to)\s+(?:https?://)?(?:www\.)?[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|in|dev|ai|co|edu|gov|app)\b\S*\s*$", "browser_navigate", 0.97))
# ── Edge-case guards (found by probing tricky wording; see tests/test_edge_cases.py). Highest priority: inserted last. ──
_DANGER_WORDS = r"(?:shut\s*down|shutdown|power\s*off|turn\s*off|restart|reboot|delete|erase|wipe|format|remove|uninstall|sleep|hibernate|log\s*off|sign\s*out)"
# "can you shut down the pc" is a request for the computer, not for Flexie to quit
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:shut\s*down|power\s*off|turn\s*off|restart|reboot)\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|system|machine)\b", "power", 0.97))
# A bare verb with no object ("open", "delete", "send") is not a command: let the agent ask what is meant.
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:open|close|delete|remove|send|call|launch|search|find|text|email|message|forward|reply|rename|move|copy|install|uninstall|download)\s*[.!?]?\s*$", "conversational", 0.5))
# Messaging "everyone" is a mass send: never a single quick command ("quit" inside it must not exit Flexie).
NL_OVERRIDES.insert(0, (r"\b(?:call|text|message|email|mail|whatsapp|dm|ping|notify)\s+(?:everyone|everybody|all\s+(?:my\s+)?(?:contacts|friends|people|of\s+them))\b", "conversational", 0.5))
# A QUESTION about a dangerous action is a question, not the action.
NL_OVERRIDES.insert(0, (rf"^\s*(?:(?:how|why|what|when|where|which)\s+(?:do|does|did|can|could|would|should|will|is|are|happens|if|to)\b|(?:what|how)\s+(?:happens|about)\b|(?:would|is|does|do|did|will|should)\s+(?:it|that|this|there)\b|(?:is|are)\s+it\b).*\b{_DANGER_WORDS}\b", "search", 0.9))
# Negation: "don't delete it", "do not shut down the pc" must never run the action they forbid.
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:don'?t|dont|do\s+not|never(?!\s*mind)|no\s+don'?t|stop\s+yourself\s+from|make\s+sure\s+(?:you\s+)?(?:don'?t|do\s+not|never))\s+\w+", "conversational", 0.9))
# Found by the twisted-command sweep (each would otherwise do the wrong thing):
# "take a picture of me" generated an AI image instead of using the camera
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:take|click|snap|capture|shoot)\s+(?:a\s+|my\s+|one\s+)?(?:picture|photo|pic|selfie|snap|photograph)"
                        r"(?:\s+of\s+(?:me|us|myself|ourselves))?(?:\s+(?:now|please|with\s+the\s+(?:camera|webcam)))?\W*$", "camera_capture", 0.97))
# "skip this song" / "play the next one" are player controls (the YouTube handler already understands them)
NL_OVERRIDES.insert(0, (r"^(?:please\s+)?(?:play\s+(?:the\s+)?)?(?:next|skip)(?:\s+(?:to\s+the\s+next\s+)?(?:song|track|video|one|it|"
                        r"this(?:\s+(?:song|track|video|one))?))?(?:\s+(?:please|now|on\s+youtube))?\s*[.!]?$", "youtube", 0.95))
# "i don't like this song" is a remark, not "play a song called that"
NL_OVERRIDES.insert(0, (r"^\s*i\s+(?:don'?t|do\s+not|dont)\s+(?:like|love|want)\s+(?:this|that|the)\s+(?:song|track|video|one|music)\b.*$",
                        "conversational", 0.9))
# "100 fahrenheit in celsius", "5 kg to pounds": unit conversion
NL_OVERRIDES.insert(0, (r"^\s*(?:convert\s+|what\s+is\s+|what'?s\s+|how\s+much\s+is\s+)?-?[\d.,]+\s*(?:degrees?\s+)?(?:fahrenheit|celsius|centigrade|kelvin|"
                        r"km|kms|kilomet(?:er|re)s?|miles?|kg|kgs|kilograms?|pounds?|lbs?|grams?|ounces?|oz|met(?:er|re)s?|feet|foot|ft|inch(?:es)?|"
                        r"cm|centimet(?:er|re)s?|mm|lit(?:er|re)s?|gallons?|ml|mph|km/?h)\s+(?:in|to|into|as)\s+\w+.*$", "convert", 0.95))
# "read the text on my screen" is a screen read
NL_OVERRIDES.insert(0, (r"\b(?:read|extract|copy|get)\s+(?:out\s+)?(?:the\s+|all\s+the\s+)?(?:text|words|writing)\s+(?:on|from|in)\s+(?:my\s+|the\s+|this\s+)?screen\b",
                        "vision_analyze", 0.97))
# "check your health" = Flexie's self-check
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:check|run|do)\s+(?:your|a|the|flexie'?s?)\s+(?:health|health\s+check|diagnostics?|self[\s-]?check)\W*$",
                        "doctor", 0.95))
# "go to github" / "visit youtube": a well-known site without ".com"
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:go\s+to|visit|navigate\s+to|take\s+me\s+to)\s+(?:github|gmail|google|stack\s*overflow|linkedin|wikipedia|"
                        r"amazon|flipkart|netflix|reddit|twitter|facebook|instagram|chatgpt|whatsapp\s+web|youtube)\W*$", "browser_navigate", 0.95))
# "don't talk out loud" is itself a command (Flexie's voice off), so it goes ahead of the negation guard above.
NL_OVERRIDES.insert(0, (r"^\s*(?:hey\s+flexi\w*[, ]+)?(?:please\s+)?(?:don'?t|dont|do\s+not|stop)\s+(?:talk|speak)(?:ing)?\s+"
                        r"(?:out\s+loud|aloud|from\s+now(?:\s+on)?)(?:\s+(?:for|until|till)\s+[\w:. ]{1,40})?\W*$", "voice_mute", 0.98))
# Mode switching phrasings seen in the telemetry log ("mode hacker", "dev mode?") plus natural ones; "go to focus mode" used to start a pomodoro.
_MODE_NAMES = r"(?:professional|developer|dev|hacker|minimal|focus|normal|default|quiet|work)"
NL_OVERRIDES.insert(0, (rf"^\s*(?:please\s+)?(?:switch|go|change|set|put\s+(?:me\s+)?in|enable|turn\s+on|activate|enter|use)\s+(?:to\s+|into\s+|me\s+(?:in|into)\s+)?"
                        rf"(?:the\s+)?{_MODE_NAMES}\s+mode\b", "mode", 0.97))
NL_OVERRIDES.insert(0, (rf"^\s*(?:set\s+)?mode\s+(?:to\s+)?{_MODE_NAMES}\b", "mode", 0.97))
NL_OVERRIDES.insert(0, (r"^\s*(?:dev|developer|normal|default|quiet|professional|hacker|minimal)\s+mode\s*[?.!]*\s*$", "mode", 0.97))
NL_OVERRIDES.insert(0, (r"\b(?:list|show|tell\s+me|read\s+out)\s+(?:me\s+)?(?:all\s+)?(?:the\s+)?(?:your\s+)?(?:available\s+)?modes\b", "mode", 0.97))
# Slangy coding requests ("yo flexie code me a snake game", "gimme a function to ...", "whip up a quick calculator app"). Found by
# routing real phrasings: the greeting prefix made the first read it as social, "gimme" read as undo, "run the tests" opened an app.
NL_OVERRIDES.insert(0, (r"\b(?:code|whip\s+up|cook\s+up|put\s+together|hack\s+together|knock\s+up)\s+(?:me\s+)?(?:up\s+)?(?:a|an|the|some)\s+"
                        r"(?:\w+\s+){0,5}(?:game|app|application|website|web\s*app|bot|api|tool|program|calculator|clock|timer|stopwatch|todo)\b",
                        "dev_build", 0.96))
NL_OVERRIDES.insert(0, (r"\b(?:make|build|create|write|set\s+up)\s+(?:me\s+)?(?:a|an)\s+(?:\w+\s+){0,3}"
                        r"(?:api|backend|server|bot|scraper|cli|library|plugin)\b", "dev_build", 0.96))
NL_OVERRIDES.insert(0, (r"\b(?:gimme|give\s+me|get\s+me|show\s+me|write\s+me|code\s+me|make\s+me|write|code)\s+(?:a|an|the|some)\s+(?:\w+\s+){0,3}"
                        r"(?:function|snippet|regex|class|method|one-?liner|algorithm|sql\s+query)\b", "code_gen", 0.92))
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:run|execute)\s+(?:all\s+|the\s+|my\s+)?(?:unit\s+|python\s+|js\s+)?"
                        r"(?:tests?|test\s+suite|pytest|npm\s+test|linter|lint)\b", "conversational", 0.5))
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:add|implement|include)\s+(?:a\s+|an\s+)?(?:\w+\s+){0,4}"
                        r"(?:to|in|into)\s+(?:my|the)\s+(?:\w+\s+){0,2}(?:website|app|project|page|code|site)\b", "conversational", 0.5))
# Health check of Flexie itself (core/doctor.py): "run diagnostics", "health check", "check yourself", "flexie doctor".
NL_OVERRIDES.insert(0, (r"\b(?:run\s+(?:a\s+|the\s+|some\s+)?(?:diagnostics?|self[\s-]?(?:test|check)|health\s*check)|"
                        r"(?:system\s+|self\s+)?health\s*check|check\s+(?:on\s+)?yourself|diagnose\s+yourself|"
                        r"flexi(?:e)?\s+doctor|are\s+you\s+(?:working|running|functioning)\s+(?:properly|correctly|fine|ok(?:ay)?|right))\b",
                        "doctor", 0.97))
# Scheduled commands (core/scheduler.py): "schedule X every day at 8am", "list my schedules", "cancel schedule 2".
# A meeting/reminder/appointment is not a scheduled command, so those keep their old routes.
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?schedule\s+"
                        r"(?!.*\b(?:reminder|meeting|appointment|call\s+with|event|interview)\b)"
                        r".+?\b(?:every|each|daily|hourly|weekly|monthly|tomorrow|tonight|today|at\s+\d|"
                        r"in\s+\d+\s+(?:min|hour)|on\s+(?:mon|tue|wed|thu|fri|sat|sun)\w*\s+at\s+\d|cron\s)",
                        "schedule", 0.96))
NL_OVERRIDES.insert(0, (r"\b(?:list|show|read|tell\s+me|what\s+are)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+)?"
                        r"(?:schedules|scheduled\s+(?:tasks|commands))\b|\bwhat(?:'s|\s+is)\s+scheduled\b|"
                        r"^\s*(?:please\s+)?(?:cancel|delete|remove|stop|clear|drop)\s+(?:the\s+|my\s+)?(?:all\s+(?:my\s+|the\s+)?)?"
                        r"(?:schedules?|scheduled\s+(?:tasks?|commands?))\b", "schedule", 0.96))
# Audit: "remind me to fix the project tomorrow" is a reminder, not a coding fix
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:remind(?:er)?\s+me|(?:set|add|create|make|schedule)\s+(?:me\s+)?(?:a\s+|an\s+)?reminder)\b", "remind_me", 0.98))
# Live test: "what is 2x3" went to the AI; plain arithmetic belongs to the calculator
NL_OVERRIDES.insert(0, (r"^\s*(?:what(?:'s|\s+is)\s+|calculate\s+|compute\s+)?(?:negative\s+|minus\s+|-)?\d+(?:\.\d+)?\s*(?:x|\*|/|\+|-|plus|minus|times|into|divided\s+by|multiplied\s+by)\s*(?:negative\s+|-)?\d+(?:\.\d+)?(?:\s*(?:x|\*|/|\+|-|plus|minus|times)\s*\d+(?:\.\d+)?)*\s*[?=.!]*\s*$", "calc", 0.97))   # the typo pass turns "remind" into "reminder"
# Audit: "create a happy birthday message for mom" is writing text, not building a project
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+|can\s+you\s+)?(?:create|write|make|draft|compose)\s+(?:me\s+)?(?:a|an|some)\s+(?:\w+\s+){0,3}"
                        r"(?:message|wish(?:es)?|poem|caption|greeting|card\s+text|toast|speech|status|bio)\b", "conversational", 0.9))
# Analysing what is ON the clipboard (clipboard) vs the clipboard history (clipboard_mgr): the generic "clipboard" rule
# took both, so "analyze my clipboard" never reached the analysis (found by evals/feature_matrix.py).
NL_OVERRIDES.insert(0, (r"\b(?:analy[sz]e|summari[sz]e|explain|translate)\s+(?:my\s+|the\s+|this\s+)?clipboard\b|"
                        r"\b(?:analy[sz]e|summari[sz]e|explain)\s+what'?s\s+(?:in|on)\s+my\s+clipboard\b",
                        "clipboard", 0.96))
# "explain this folder" / "what is this directory": the folder explainer, not a web search for the words.
NL_OVERRIDES.insert(0, (r"^\s*(?:please\s+)?(?:explain|describe|summari[sz]e|what(?:'s|\s+is)(?:\s+in)?)\s+"
                        r"(?:this|the\s+current|my\s+current)\s+(?:folder|directory)\b", "dev_explain", 0.96))
_NL_COMPILED =[(re.compile(p, re.IGNORECASE), i, c) for p, i, c in NL_OVERRIDES]
_TYPO_KEYS = list(TYPO_MAP.keys())
_TYPO_MAXLEN = max(map(len, _TYPO_KEYS))



def _hasw(text: str, words) -> bool:
    """Whole-word (plural allowed) match: 'app' is not in 'appointment' or 'happy', 'py' is not in 'happy'."""
    return any(re.search(r"\b" + re.escape(w) + r"s?\b", text) for w in words)


_REMIND_LEAD = re.compile(r"^\s*(?:please\s+)?(?:remind\s+me|set\s+(?:a\s+)?reminder|take\s+a\s+note|note\s+that|add\s+(?:a\s+)?(?:note|to-?do))\b")

# ── PC power only for an instruction that starts with a power verb ─────────────────────────────────────────────
# "sleep" / "lock" run immediately (no code word), so "i'm going to sleep now" or "my laptop goes to sleep too fast"
# put the PC to sleep. A power word in a statement or question is conversation; a named app is closed instead;
# Flexie itself ("restart flexie") is never the PC.
_POWER_LEAD = re.compile(
    r"^\s*(?:(?:hey|hi|ok(?:ay)?)\s+)?(?:flexi\w*[,.]?\s+)?(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:(?:go\s+ahead\s+(?:and\s+)?)?(?:shut\s*down|power\s*(?:off|down)|turn\s+(?:off|of)|restart|reboot|lock|"
    r"sleep|hibernate|suspend|log\s*(?:off|out)|sign\s*out|put)\b|cancel\b|abort\b)")
_POWER_SELF = re.compile(r"\b(?:flexi\w*|yourself|the\s+assistant|assistant|this\s+app)\b")
_POWER_DEVICE = re.compile(r"\b(?:pc|computer|laptop|system|machine|device|screen|windows|desktop)\b")
_POWER_VERB_TARGET = re.compile(r"^\s*(?:please\s+)?(shut\s*down|close|kill|turn\s+off|restart|reboot|lock|sleep)\s+"
                                r"(?:the\s+|my\s+|this\s+)?([a-z][\w.+ -]{1,30}?)\s*$")
_POWER_NOT_A_TARGET = re.compile(r"^(?:in|at|after|within|now|right|down|up|it|everything|all|immediately|please)\b|\d")


def _power_guard(command: str, result: tuple) -> tuple:
    t = " ".join((command or "").lower().split())
    t = re.sub(r"^(?:hey|hi|ok(?:ay)?)\s+flexi\w*[,.]?\s*|^flexi\w*[,.]?\s+", "", t)
    if _POWER_SELF.search(t) and not _POWER_DEVICE.search(t):
        return ("conversational", 0.9)            # "restart flexie": not the PC
    m = _POWER_VERB_TARGET.match(t)
    if m and not _POWER_DEVICE.search(m.group(2)) and not _POWER_NOT_A_TARGET.match(m.group(2).strip()):
        if re.match(r"shut\s*down|close|kill", m.group(1)):
            return ("app_op", 0.95)               # "shutdown chrome" closes Chrome
        return ("conversational", 0.0)            # "restart the router", "turn off the lights": not this PC
    if not _POWER_LEAD.match(t):
        return ("conversational", 0.0)            # a statement or question that mentions a power word
    return result


# "exit notepad" / "quit the browser" name another app: close it. Only a bare "exit" / "quit", or Flexie itself
# ("exit flexie", "quit yourself", "goodbye"), ends Flexie. Before this guard, "exit chrome" quit Flexie.
_EXIT_VERB = re.compile(r"^\s*(?:please\s+)?(?:exit|quit|terminate|close)(?:\s+out)?(?:\s+of)?\s+(?:the\s+|my\s+)?(?P<obj>.+?)"
                        r"[\s.!]*$", re.I)
_EXIT_SELF = re.compile(r"^(?:flexi\w*|yourself|you|the\s+assistant|assistant|now|for\s+now|please|everything|"
                        r"the\s+app|this\s+app|program|the\s+program)$", re.I)


def _exit_guard(command: str, result: tuple) -> tuple:
    m = _EXIT_VERB.match(" ".join((command or "").lower().split()))
    if m and not _EXIT_SELF.match(m.group("obj").strip()):
        return "app_op", 0.95
    return result


def _synonyms_on() -> bool:
    return os.environ.get("FLEXIE_ROUTER_SYNONYMS", "on").strip().lower() not in ("0", "off", "false", "no")


class IntentRouter:
    """Enhanced Intent Routing Engine with strict priority hierarchy and advanced DOM automation."""
    def __init__(self):
        # Intent map: (tag, triggers, priority)
        self.intents = [
            ("undo", [
                "undo", "revert", "go back", "reverse", "cancel that",
                "undo that", "take it back", "nevermind", "never mind", "scratch that",
                "disregard", "ignore that", "my bad", "oops"
            ], 0),

            ("voice_macro", [
                "start coding mode", "research mode", "start macro",
                "begin coding", "enter coding", "activate macro", "run macro"
            ], 1),
            ("daily_briefing", [
                "good morning flexie", "daily briefing", "whats on my agenda",
                "morning briefing", "system report", "good morning",
                "morning update", "today's plan", "what's on my schedule",
                "what do i have today", "start my day", "daily summary"
            ], 1),
            ("meeting_mode", [
                "start meeting mode", "meeting mode", "begin meeting mode",
                "stop meeting mode", "end meeting mode", "enter meeting",
                "join meeting", "meeting started", "in a meeting"
            ], 1),
            ("dictation_mode", [
                "start dictation", "begin dictation", "stop dictation",
                "end dictation", "dictation mode", "start typing",
                "begin typing", "transcribe", "speech to text"
            ], 1),
            ("take_note", [
                "take a note", "remember this", "save this idea", "make a note",
                "write this down", "note this", "jot down", "note to self",
                "save note", "create note", "add note"
            ], 1),
            ("memory_search", [
                "what did we discuss", "last project idea", "what did i save",
                "search memory", "find my notes", "what did i write",
                "recall note", "search notes"
            ], 1),

            ("exit", [
                "bye", "exit", "terminate", "quit", "shutdown flexie",
                "shutdown assistant", "stop assistant",
                "close yourself", "deactivate", "goodbye", "bye flexie", "buy flexie", "by flexie", "buy flexi", "by flexi",
                "see you later", "see ya", "catch you later", "i'm done",
                "that's all", "we're done", "end session", "sign off",
                "log off", "power down", "shut down", "close flexie"
            ], 1),

            ("browser_control", [
                "click on", "click the", "fill field", "type in", "submit form",
                "press key", "scroll down", "scroll up", "scroll more", "click it",
                "fill my name", "type my email", "submit this", "capture page",
                "screenshot page", "screenshot website", "press enter", "hit enter",
                "scroll to top", "scroll to bottom", "select all", "copy text",
                "paste here", "click submit", "press tab", "click that button",
                "hover on", "hover over", "hover element", "select from", "choose from",
                "click button", "dom click", "dom type", "inspect elements",
                "interactive elements", "show buttons", "show inputs", "type into"
            ], 2),

            ("browser_tabs", [
                "new tab", "switch tab", "close tab", "list tabs", "show tabs",
                "open a new tab", "go to tab", "close this tab", "tab one",
                "tab two", "tab three", "next tab", "previous tab", "switch to tab",
                "open new tab", "create tab", "which tab", "tab count"
            ], 2),

            ("browser_extract", [
                "extract text", "extract data", "summarize page", "read table",
                "get links", "extract table", "scrape page", "summarize this page",
                "get all links", "copy page text", "get page content",
                "what's on this page", "read this page", "interactive elements",
                "find buttons", "find input fields", "multi tab research", "deep search"
            ], 2),

            ("play_youtube", [
                "play on youtube", "play song on youtube", "play music on youtube",
                "play some", "play the song", "play video", "play music",
                "play a song", "start playing", "on youtube play", "play it again",
                "put on some music", "play some tunes", "play something",
                "let's listen to", "can you play", "i want to hear",
                "play a video", "play that song", "resume playing",
                "start the music", "queue up", "put on"
            ], 3),

            ("gmail", [
                "check gmail", "read emails", "unread mail", "open inbox",
                "draft email", "check my mail", "any new emails",
                "do i have mail", "email inbox", "check inbox",
                "read my emails", "new messages", "email notifications"
            ]),
            ("github", [
                "github repo", "clone repo", "analyze repo", "github status",
                "check github", "github notifications", "pull requests",
                "github issues", "open github"
            ]),

            ("mode", [
                "set mode", "switch mode", "change mode", "change the mode",
                "mode to", "developer mode", "study mode", "professional mode",
                "hacker mode", "minimal mode", "focus mode", "alert mode",
                "hackathon mode", "enter mode", "activate mode",
                "go professional", "go minimal", "go focus"
            ], 3),

            ("power", [
                "shutdown", "restart", "sleep", "lock", "shutdown pc",
                "restart pc", "lock screen", "reboot", "power off",
                "hibernate", "restart computer", "lock laptop", "log off",
                "turn off", "turn device off", "turn my device off",
                "turn off pc", "turn pc off", "turn off computer",
                "shut down the pc", "restart my computer", "put to sleep",
                "lock my screen", "log out", "sign out"
            ], 4),

            ("browser_navigate", [
                "open website", "go to website", "navigate to", "open url",
                "visit page", "open it again", "refresh page", "open site",
                "go to site", "browse to", "load website", "go to page",
                "open that link", "navigate to page"
            ], 5),

            ("youtube", [
                "youtube", "search youtube", "open youtube", "search on youtube",
                "watch on youtube", "on youtube", "youtube channel",
                "skip ad", "skip the ad", "skip the add",
                "next video", "next song", "skip song", "skip video",
                "pause video", "resume video", "video info",
                "fullscreen", "show full screen", "show in full screen",
                "slow down video", "speed up video", "enable captions",
                "turn on subtitles", "video settings", "video quality"
            ], 4),

            ("browser_search", [
                "in chrome", "in firefox", "in edge", "using browser",
                "with chrome", "open in chrome", "open in firefox",
                "on chrome", "on edge", "search in browser",
                "look up in browser", "browse for"
            ], 6),

            ("multi_tab_research", [
                "research", "compare", "research latest", "look into",
                "investigate", "deep dive", "explore topic"
            ], 6),

            ("remind_me", [
                "remind me", "remind me to", "reminder me", "reminder me to",
                "set a reminder", "set reminder", "set an alarm",
                "remember to", "schedule a reminder", "reminder for",
                "don't let me forget", "make sure i remember",
                "i need to remember", "remind me about",
                "can you remind me", "put in my calendar"
            ], 3),

            ("list_reminders", [
                "list reminders", "list my reminders", "show reminders",
                "show reminder", "display reminders", "what reminders",
                "pending reminders", "list reminder", "what are my reminders",
                "do i have reminders", "any reminders", "reminder list",
                "show my reminders", "reminders pending"
            ], 3),

            ("media", [
                "volume", "sound", "mute", "unmute", "brightness", "dim",
                "light up", "spotify", "vlc", "louder", "quieter",
                "stop music", "pause music", "resume music",
                "volume up", "volume down", "turn volume", "turn up",
                "turn down", "mute it", "unmute it", "brighten",
                "dim the screen", "increase brightness", "decrease brightness",
                "max volume", "min volume"
            ], 7),

            ("app_op", [
                "open", "launch", "run", "start", "close", "stop", "kill app",
                "terminate app", "end process", "start application",
                "cloe", "opn", "strt", "lunch", "open up", "fire up",
                "boot up", "spin up", "shut app", "close that", "kill that"
            ], 8),

            ("vision_analyze", [
                "analyze screen", "analyze my screen", "analyse screen",
                "analyse my screen", "describe screen", "what is on my screen",
                "look at this", "what do you see", "what's on screen",
                "screen analysis", "analyze this", "describe what you see"
            ], 9),
            ("vision_debug", [
                "debug my code", "debug screen", "fix my error",
                "why is this failing", "debug this", "what's wrong",
                "find the bug", "error here", "fix this code",
                "what's the issue", "why isn't this working"
            ], 9),
            ("vision_read", [
                "read screen", "ocr", "read text", "grab text",
                "extract text from screen", "what does screen say",
                "read what's on screen", "copy text from screen"
            ], 9),
            ("vision_capture", [
                "screenshot", "capture screen", "take a snap", "snapshot",
                "take a picture of screen", "capture this", "take screenshot",
                "screen capture", "grab screen", "snap the screen"
            ], 9),
            ("camera_capture", [
                "take a picture", "take a pic", "take photo", "take a photo",
                "capture image", "capture photo", "snap photo", "open camera",
                "start camera", "camera on", "take selfie"
            ], 9),
            ("vision_show", [
                "show screenshot", "open screenshot", "view last screen",
                "show it", "show that", "show last capture", "open last snap",
                "view screenshot", "show me the screenshot"
            ], 9),
            ("vision_manage", [
                "delete screenshot", "remove snap", "screenshot folder",
                "open captures", "screenshot gallery", "all screenshots",
                "manage screenshots", "screenshot history"
            ], 9),

            ("dev_explain", [
                "what is this folder", "summarize files", "project overview",
                "what's in this directory", "explain this folder",
                "folder contents", "directory listing"
            ], 9),
            ("repo_analyzer", [
                "analyze this repository", "explain this codebase",
                "show architecture of this project", "analyze repo",
                "repo analysis", "codebase overview", "project structure"
            ], 9),
            ("project_explainer", [
                "explain this project", "teach me this codebase",
                "how does this system work", "explain project",
                "what does this project do", "project explanation"
            ], 9),
            ("bug_hunter", [
                "find bugs", "audit this repository", "find dead code",
                "audit codebase", "code review", "find issues",
                "security audit", "find vulnerabilities"
            ], 9),
            ("test_generator", [
                "generate tests", "create unit tests", "create integration tests",
                "write tests", "add tests", "test coverage",
                "generate test cases", "write unit tests"
            ], 9),
            ("sdd_build", [
                "build a", "build an", "build me a", "create a", "create an",
                "create me a", "code a", "write an app", "build app",
                "create project", "build project", "scaffold", "scaffold a"
            ], 9),

            ("file_rename", [
                "rename", "rename folder", "rename file", "change name of",
                "change the name of", "rname", "rename this", "rename that",
                "what should i call this", "give it a new name"
            ], 10),
            ("file_delete", [
                "delete file", "delete folder", "remove file", "remove folder",
                "erase file", "erase folder", "delte", "delete this",
                "remove this", "trash it", "bin it", "get rid of"
            ], 10),
            ("file_save", [
                "save file", "save this as", "create a file", "write a file",
                "save my note", "create document", "pate a document",
                "paste document", "create a doc", "write document",
                "save as", "export as", "save to file", "write to file",
                "create new file", "save this document",
                "save result", "save the result", "save the output",
                "save to downloads", "save to desktop", "save to documents",
                "write result to file", "export to file",
            ], 10),

            ("file_op", [
                "organize desktop", "create folder", "find file", "move file",
                "folder open", "clean desktop", "desktop files", "new folder",
                "create a folder", "make a folder", "make new folder",
                "create directory", "organize files", "sort files",
                "find folder", "open folder", "list files"
            ], 2),

            ("knowledge_search", [
                "search my files", "find in my documents", "what do my notes say",
                "search for in files", "search indexing", "recent documents",
                "search my computer", "find document", "look for file",
                "search downloads", "search desktop"
            ], 11),

            ("intel", [
                "what should i do", "any suggestions", "suggest me something",
                "what features am i missing", "how can you help me",
                "proactive mode", "what can you do", "help me out",
                "what do you recommend", "any ideas", "give me ideas"
            ], 3),
            ("briefing", [
                "daily briefing", "morning brief", "what's my day look like",
                "tell me the news", "what's the weather", "give me a briefing",
                "day overview", "today's briefing", "morning update"
            ], 3),
            ("clipboard", [
                "analyze my clipboard", "what's in my clipboard",
                "summarize my clipboard", "explain this text",
                "explain my clipboard", "clipboard content",
                "what did i copy", "analyze clipboard"
            ], 3),

            ("auto_save", [
                "start auto save", "stop auto save", "enable auto save",
                "disable auto save", "automatic save", "toggle auto save",
                "auto save on", "auto save off"
            ], 5),
            ("save_active", [
                "save this file", "save current file", "save my work",
                "save this doc", "save the document", "control s",
                "save now", "save changes"
            ], 5),

            ("dev_build", [
                "create a project", "build a project", "start a new project",
                "generate code for", "code a project for", "autonomous build",
                "build a website", "create a website", "build an app",
                "create an app", "build a basic", "scaffold project",
                "new project", "start project"
            ], 10),
            ("job_status", [
                "job status", "build status", "project status", "status of build",
                "status of job", "how is the build going", "check build"
            ], 11),
            ("job_pause", [
                "pause build", "pause the build", "pause project", "pause job"
            ], 11),
            ("job_resume", [
                "resume build", "resume the build", "resume project", "resume job"
            ], 11),
            ("job_cancel", [
                "cancel build", "cancel the build", "stop the build", "cancel project", "cancel job"
            ], 11),
            ("job_undo", [
                "undo last phase", "undo build phase", "undo phase", "rollback phase", "undo project phase"
            ], 11),
            ("dev", [
                "git status", "git diff", "git commit", "run python",
                "execute script", "terminal execute", "analyze traceback",
                "run terminal", "git push", "git pull", "git add",
                "run command", "execute command"
            ], 12),

            ("comm", [
                "email", "whatsapp", "message", "send mail", "compose",
                "inbox", "check mail", "send message", "text someone",
                "reply to email", "forward email"
            ], 13),

            ("voice", [
                "speak faster", "speak shower", "talking speed", "voice rate",
                "talk faster", "talk slower", "voice test", "test voice",
                "can you hear me", "change voice", "voice settings",
                "speak louder", "speak softer", "slow down", "speed up"
            ], 15),

            ("social", [
                "hello", "hi", "hey flexie", "how are you", "good morning",
                "thanks", "thank you", "good night", "what's up",
                "hey there", "are you there", "how's it going",
                "nice to meet you", "long time no see", "howdy",
                "greetings", "welcome", "cheers", "appreciate it",
                "no problem", "you're welcome", "good afternoon",
                "good evening", "sup", "yo", "hola", "namaste"
            ], 16),

            ("search", [
                "search for", "search", "google", "find out", "wikipedia",
                "define", "who is", "what is", "where is", "lyrics for",
                "price of", "leetcode", "lead code", "leet code", "cheat code",
                "earch for", "arch for", "find info on", "tell me about",
                "what's a", "search on chrome", "search in chrome",
                "google search", "earch", "arch", "look up", "look into",
                "find me", "help me find", "what do you know about",
                "explain", "how does", "how do", "what causes",
                "why does", "tell me more about", "give me info on",
                "information about", "details about", "research"
            ], 2),

            ("calc", [
                "calculate", "plus", "minus", "divided by", "times",
                "math problem", "what is", "what's", "compute",
                "do the math", "figure out", "solve", "add",
                "subtract", "multiply", "divide", "percentage",
                "what's the total", "how much is", "math"
            ], 18),

            ("convert", [
                "convert", "conversion", "how many miles", "how many kilometers",
                "how many pounds", "how many kilograms", "dollars to",
                "rupees to", "euros to", "miles to", "kilometers to",
                "inches to", "centimeters to", "pounds to", "kilograms to",
                "celsius to", "fahrenheit to", "change units",
                "unit conversion", "what is in", "equivalent to",
                "how much is in", "swap units", "rate"
            ], 13),

            ("translate", [
                "translate", "translation", "translate this to", "say it in",
                "in spanish", "in french", "in hindi", "in german",
                "in japanese", "in chinese", "in korean", "in arabic",
                "in portuguese", "in italian", "in russian",
                "what is in spanish", "how do you say", "translate to"
            ], 14),

            ("status", [
                "battery", "cpu", "ram", "memory usage", "system status",
                "pc status", "laptop status", "performance", "system health",
                "how's my pc", "system info", "computer status",
                "resource usage", "disk space", "storage"
            ], 16),

            ("memory", [
                "remember", "forget", "recall", "save this", "what did i say",
                "what do you know", "keep in mind", "list memory", "what did i save",
                "save to memory", "store this", "memorize"
            ], 11),

            ("weather", [
                "weather", "temperature", "forecast", "is it raining",
                "will it rain", "how hot", "how cold", "humidity",
                "wind speed", "weather today", "weather tomorrow",
                "weather forecast", "climate", "is it cold outside",
                "is it hot outside", "should i bring umbrella",
                "what's the temp", "how's the weather",
                "what's it like outside", "weather in",
                "what's the forecast", "is it going to rain",
                "sunrise", "sunset", "uv index", "air quality"
            ], 7),

            ("image_gen", [
                "generate image", "create image", "make image", "draw",
                "design image", "create picture", "generate picture",
                "make picture", "draw image", "produce image",
                "show me image", "create artwork", "generate artwork",
                "draw me", "create a drawing", "make an illustration",
                "design a logo", "generate a photo", "create a graphic",
                "visualize", "picture of", "image of", "show me a picture",
                "create visual", "generate visual"
            ], 8),

            ("news", [
                "news", "headlines", "what's happening", "current events",
                "today news", "tech news", "sports news", "world news",
                "breaking news", "what's new", "news today", "latest news",
                "news summary", "any news", "what's going on in the world",
                "news around the world", "today's headlines",
                "top stories", "news brief", "daily news",
                "give me the news", "catch me up", "what happened today"
            ], 8),

            ("alarm", [
                "set alarm", "alarm for", "wake me", "set timer",
                "timer for", "countdown", "count down", "timer", "alarm",
                "wake me up", "remind me in", "set reminder for",
                "how long until", "start timer", "stop timer",
                "cancel timer", "how much time left", "time remaining",
                "set a countdown", "5 minute timer", "10 minute timer",
                "half hour timer", "hour timer"
            ], 10),

            ("pdf", [
                "read pdf", "open pdf", "summarize pdf", "analyze pdf",
                "extract pdf", "pdf file", "read document", "summarize document",
                "what does this pdf say", "pdf content", "scan pdf",
                "review pdf", "pdf summary", "get pdf text",
                "extract text from pdf", "pdf reader", "open document"
            ], 9),

            ("clipboard_mgr", [
                "clipboard history", "show clipboard", "what did i copy",
                "copy to clipboard", "paste from clipboard", "search clipboard",
                "clear clipboard", "clip history", "clipboard search",
                "clipboard contents", "what's in clipboard",
                "recent copies", "paste last", "copy that",
                "copy this", "clipboard manager"
            ], 5),

            ("local_code_search", [
                "search my code", "search the code", "search code", "find in code",
                "search project", "find in project", "code search", "local code search",
                "find function", "find class", "grep for", "search codebase",
                "find in my project", "search my project", "search this project",
                "find implementation", "search for function", "search for class",
            ], 4),

            ("summarize", [
                "summarize", "summary", "summarize file", "summarize document",
                "summarize url", "summarize page", "summarize article",
                "brief summary", "give me summary", "what does this say",
                "tldr", "tl;dr", "short version", "brief overview",
                "quick summary", "condense", "shorten", "abbreviate",
                "give me the gist", "what's this about", "run down"
            ], 6),

            ("awareness", [
                "who am i", "who are you", "tell me about yourself", "what are you",
                "your name", "your stats", "your statistics", "how you doing",
                "your personality", "what are you like", "describe yourself",
                "what do you know", "what have you learned", "your knowledge",
                "what can you do", "introduce yourself", "tell me about flexie",
                "your capabilities", "what are your skills",
                "how do you work", "what makes you tick"
            ], 3),

            ("memory_system", [
                "remember that", "remember this", "keep in mind", "don't forget",
                "what do you remember", "what have you learned", "recall",
                "memory stats", "memory status", "how much do you remember",
                "recent conversations", "what did we talk about",
                "conversation history", "search memory", "popular topics",
                "what topics", "most discussed", "what have we discussed",
                "our chat history", "what did you learn about me",
                "tell me what you know", "your memory"
            ], 3),

            ("notification", [
                "notify me", "set notification", "set a notification",
                "notification for", "alert me", "set alert",
                "remind me at", "remind me on", "send notification",
                "give me a notification", "ping me", "buzz me",
                "nudge me", "heads up", "give me a heads up",
                "alert me when", "notify when", "let me know"
            ], 4),

            ("wiki", [
                "wiki", "wikipedia", "search wiki", "look up wiki",
                "wiki search", "wiki lookup", "search on wikipedia",
                "wikipedia article", "wiki page", "wikipedia page",
                "what does wikipedia say", "according to wikipedia",
                "wiki summary", "read wiki"
            ], 6),

            ("jokes", [
                "joke", "jokes", "tell me a joke", "make me laugh",
                "say something funny", "funny", "humor", "comedy",
                "programming joke", "dad joke", "pun", "tell me something funny",
                "i'm bored", "cheer me up", "make me smile", "be funny",
                "got any jokes", "say a joke", "another joke", "one more joke",
                "what's funny", "make me giggle", "crack a joke",
                "tell a joke", "joke of the day", "funny joke"
            ], 5),

            ("quotes", [
                "a quote", "quotes", "motivational quote", "inspire me",
                "inspirational quote", "quote of the day", "famous saying",
                "motivate me", "wisdom", "inspiration",
                "give me a quote", "quote me something", "what's a good quote",
                "words of wisdom", "inspire", "encourage me",
                "pick me up", "uplifting quote", "daily quote",
                "life quote", "philosophy", "proverb"
            ], 5),

            ("password", [
                "generate password", "create password", "new password",
                "random password", "password generator", "make password",
                "strong password", "secure password", "password strength",
                "check password", "passphrase", "generate a password",
                "i need a password", "make me a password",
                "create a new password", "password please",
                "secure passphrase", "generate passphrase",
                "how strong is my password", "is my password secure",
                "password checker", "strength check"
            ], 4),

            ("qr_code", [
                "qr code", "qrcode", "generate qr", "create qr",
                "make qr", "scan qr", "qr generate", "qr for",
                "qr code for", "generate a qr code", "create a qr code",
                "make a qr code", "i need a qr code", "qr please",
                "encode as qr", "qr with", "qr of"
            ], 5),

            ("dictionary", [
                "define", "definition", "meaning of", "what does mean",
                "dictionary", "lookup word", "synonym", "antonym",
                "spell", "how do you spell", "word meaning",
                "what does this word mean", "lookup", "define this word",
                "what is the definition", "synonyms for", "antonyms for",
                "opposite of", "similar to", "spelling of",
                "how to spell", "pronunciation", "part of speech"
            ], 5),

            ("facts", [
                "fact", "facts", "random fact", "tell me a fact",
                "fun fact", "did you know", "interesting fact",
                "learn something", "fact of the day", "trivia",
                "tell me something interesting", "give me a fact",
                "i'm curious", "blow my mind", "surprise me",
                "tell me something new", "did you know that",
                "what's an interesting fact", "random knowledge",
                "obscure fact", "cool fact"
            ], 5),

            ("pomodoro", [
                "pomodoro", "focus timer", "start focus", "focus session",
                "work timer", "break timer", "pomodoro timer",
                "start pomodoro", "stop pomodoro", "pomodoro status",
                "start working", "focus mode timer", "productivity timer",
                "25 minute timer", "work break", "time to focus",
                "start a pomodoro", "begin focus session",
                "how many sessions", "pomodoro count", "break time"
            ], 4),

            ("ip_lookup", [
                "ip lookup", "ip address", "my ip", "public ip",
                "what is my ip", "whats my ip", "ip info", "lookup ip",
                "ip of", "find ip", "what's my public ip",
                "what's my ip address", "check my ip", "ip details",
                "where am i", "my network info", "ip location",
                "lookup ip address", "check ip", "find ip address"
            ], 5),

            ("text_tools", [
                "word count", "character count", "count words", "count chars",
                "reverse text", "uppercase", "lowercase", "title case",
                "sentence case", "snake case", "camel case", "kebab case",
                "remove duplicates", "sort lines", "slugify", "wrap text",
                "extract emails", "extract urls", "extract numbers",
                "text tools", "text utility", "text tools",
                "make uppercase", "make lowercase", "all caps",
                "count characters", "how many words", "how many characters",
                "text processor", "string tools", "text manipulation",
                "convert to uppercase", "convert to lowercase",
                "sort text", "wrap lines", "text editor"
            ], 6),

            ("hash_encoder", [
                "md5", "sha1", "sha256", "sha512", "hash",
                "base64 encode", "base64 decode", "hex encode", "hex decode",
                "binary encode", "binary decode", "morse encode",
                "encode text", "decode text", "encoder", "decoder",
                "hash this", "hash it", "md5 hash", "sha hash",
                "base64", "hex", "binary code", "morse code",
                "encoding", "decoding", "encode that", "decode that",
                "cryptographic hash", "checksum", "digest"
            ], 6),

            ("json_fmt", [
                "format json", "pretty json", "json format", "json pretty",
                "minify json", "json minify", "validate json", "json validate",
                "json info", "json keys", "flatten json", "json tools",
                "beautify json", "prettify json", "json beautifier",
                "check json", "lint json", "json lint", "parse json",
                "json parser", "json formatter", "format this json",
                "json pretty print", "json minifier"
            ], 6),

            ("color_info", [
                "color", "colour", "color info", "colour info",
                "color lookup", "hex to", "random color", "complementary color",
                "color of", "what color", "color meaning",
                "colour info", "colour lookup", "what colour",
                "color name", "hex code", "rgb value", "color palette",
                "color scheme", "what's the hex", "convert color",
                "color code", "html color", "css color"
            ], 7),

            ("lorem", [
                "lorem ipsum", "lorem", "generate text", "placeholder text",
                "dummy text", "sample text", "fake text", "lorem generator",
                "need some text", "filler text", "lorem text",
                "generate placeholder", "give me some text",
                "i need dummy text", "lorem for me", "text filler",
                "generate lorem", "lorem paragraphs"
            ], 7),

            ("uuid", [
                "uuid", "generate uuid", "new uuid", "uuid v4", "uuid v1",
                "uuid generator", "batch uuid", "check uuid", "validate uuid",
                "uuid valid", "uuid timestamp", "create uuid",
                "i need a uuid", "generate a uuid", "new unique id",
                "unique identifier", "uuid please", "uuids",
                "batch of uuids", "uuid v5"
            ], 6),

            ("tip_calc", [
                "tip", "tip calculator", "calculate tip", "bill split",
                "split bill", "how much tip", "tip on", "split check",
                "calculate gratuity", "gratuity calculator",
                "how much should i tip", "what tip should i leave",
                "split the check", "split the tab", "divide the bill",
                "tip percentage", "bill calculator", "restaurant bill",
                "how much per person", "even split"
            ], 6),

            ("body_metrics", [
                "bmi", "calculate bmi", "body mass index", "bmr",
                "metabolic rate", "ideal weight", "calories burned",
                "calorie calculator", "body fat", "body metrics",
                "what's my bmi", "am i overweight", "am i underweight",
                "how many calories", "how many calories do i burn",
                "calories burned while", "my ideal weight",
                "basal metabolic rate", "calculate calories",
                "weight calculator", "health metrics"
            ], 6),

            ("age_calc", [
                "age", "calculate age", "how old", "age calculator",
                "days between", "date difference", "next birthday",
                "zodiac", "star sign", "horoscope", "add days", "subtract days",
                "how old am i", "how old is", "what's my age",
                "calculate the age", "age difference",
                "how many days until", "when is my birthday",
                "what's my zodiac sign", "what's my star sign",
                "date calculator", "days until birthday",
                "how many days since",                 "time between dates"
            ], 6),

            ("code_gen", [
                "generate code", "write code", "create code", "get code",
                "python code", "java code", "javascript code", "html code",
                "binary search code", "sorting code", "fibonacci code",
                "write a program", "create a program", "generate a program",
                "code for", "program for", "implementation of",
                "algorithm code", "function code", "class code",
                "write script", "create script", "generate script",
                "python script", "java script", "code generator",
            ], 8),

            ("research", [
                "research", "look up", "find out", "google", "search the web",
                "search online", "search the internet", "research this",
                "look up information", "find information about", "research about",
                "search for information", "what is", "tell me about",
                "explain", "how does", "why does", "what causes",
                "what are the benefits", "what are the differences",
            ], 7),

            ("automation", [
                "schedule", "automate", "every day", "every hour", "daily at",
                "run daily", "run hourly", "cron", "repeat", "scheduled job",
                "list automations", "show automations", "remove automation",
                "cancel automation", "automation",
            ], 6),

            ("file_save", [
                "save file", "save this as", "create a file", "write a file",
                "save my note", "create document", "pate a document",
                "paste document", "create a doc", "write document",
                "save as", "export as", "save to file", "write to file",
                "create new file", "save this document",
                "save result", "save the result", "save the output",
                "save to downloads", "save to desktop", "save to documents",
                "write result to file", "export to file",
            ], 10),
        ]

        # Precompile every trigger regex once so the hot routing path never
        # recompiles patterns. List of (intent, [(compiled_pattern, raw_trigger)], priority)
        self._compiled: list[tuple[str, list, int]] = []
        for intent_data in self.intents:
            intent, triggers = intent_data[0], intent_data[1]
            priority = intent_data[2] if len(intent_data) > 2 else 99
            compiled_triggers = [
                (re.compile(r"\b" + re.escape(t) + r"\b", re.IGNORECASE), t)
                for t in triggers
            ]
            self._compiled.append((intent, compiled_triggers, priority))

        self._sorted_compiled = sorted(self._compiled, key=lambda x: x[2])

    def route_dynamic(self, command: str, brain_instance, context: str = "") -> tuple[str, float, dict]:
        """Agentic routing using LLM with short-term context awareness."""
        prompt = f"""
        Recent Conversation Context:
        {context}

        Analyze the following user command for a desktop AI assistant named Flexie.
        User Command: "{command}"

        Available Intents:
        - file_save (creating files/scripts)
        - file_op (folder creation, organization)
        - app_op (launching apps)
        - browser_navigate (opening websites)
        - play_youtube (playing music/videos)
        - knowledge_search (searching local files/notes)
        - search (web search)
        - conversational (general chat)
        - dev_build (creating/building autonomous software projects, web apps, calendars, tools, dashboards, or websites - use this for any app, software, or project build request)
        - job_resume (resuming or auto-healing a paused or failed software build task; use when user says resume/fix/retry/continue the app/build/task)
        - complex (multi-step tasks that don't match the above)
        - artifact_open (open/show the active generated file)
        - artifact_run (run/execute the active generated file)
        - artifact_edit (modify/update the active generated file)
        - artifact_extend (create another file linked to the active generated file)

        Return a JSON object:
        {{
            "intent": "str",
            "confidence": float (0.0 to 1.0),
            "params": {{ "target": "str", "action": "str", "query": "str" }},
            "steps": ["step1", "step2"] (only for complex intent),
            "topic": "str (current conversation topic)",
            "goal": "str (high-level active goal)"
        }}

        IMPORTANT FOR COMPLEX/COMPOUND COMMANDS:
        If the user command contains multiple actions connected by 'and' or 'then', classify intent as "complex" and generate sequential steps.
        Decompose compound tasks into concise, single-action steps. Each step should be ONE clear action.
        Example: "search for photosynthesis and open a document and write the result"
        Should yield:
        "steps": [
            "search for photosynthesis",
            "create a document named photosynthesis",
            "paste the response"
        ]

        CRITICAL RULES FOR STEPS:
        - Each step must be a SINGLE action (one verb, one target)
        - Steps should be SHORT and specific (under 10 words each)
        - Break complex actions into separate steps
        - Example: "search alesa and save result as document" should be:
          ["search for alesa", "save the search result as a document in Downloads"]
        - NEVER combine multiple actions into one step
        """
        try:
            res_raw = brain_instance.ask(prompt, system_override="You are a tool router. Return ONLY valid JSON.", use_rag=False)
            if not res_raw or not isinstance(res_raw, str):
                raise ValueError("empty LLM response")
            # Simple JSON extraction (guarded: non-JSON output falls back to route())
            import json
            match = re.search(r'\{.*\}', res_raw, re.DOTALL)
            if match is None:
                raise ValueError("no JSON object in LLM response")
            try:
                data = json.loads(match.group())
            except (json.JSONDecodeError, ValueError) as _je:
                logging.debug("[core/router.py:1026] JSON decode failed: %s", _je)
                raise ValueError("invalid JSON in LLM response") from _je
            merged_params = data.get("params", {})
            if "steps" in data:
                merged_params["steps"] = data["steps"]
            if "topic" in data:
                merged_params["topic"] = data["topic"]
            if "goal" in data:
                merged_params["goal"] = data["goal"]
            return data.get("intent", "conversational"), data.get("confidence", 0.0), merged_params
        except Exception as _e:
            logging.debug("[core/router.py:1026] Swallowed exception: %s: %s", type(_e).__name__, _e)
            try:
                fallback_intent, fallback_conf = self.route(command)
                return fallback_intent, fallback_conf, {}
            except Exception:
                return "conversational", 0.0, {}

    def route(self, command: str) -> tuple[str, float]:
        result = self._guarded(command)
        # Second chance (core/router_synonyms.py): an unrecognised phrasal verb ("bring up the calculator", "crank it
        # up") is retried in its plain form. Exact commands that already route are never rewritten.
        if (result[0] == "conversational" or result[1] < 0.8) and _synonyms_on():
            from core.router_synonyms import rewrite
            alt = rewrite(command)
            if alt and alt != command.strip().lower():
                again = self._guarded(alt)
                if again[0] != "conversational" and again[1] >= 0.9:
                    return again[0], 0.9
        return result

    def _guarded(self, command: str) -> tuple[str, float]:
        result = self._route(command)
        if result and result[0] == "power":
            return _power_guard(command, result)
        if result and result[0] == "exit":
            return _exit_guard(command, result)
        return result

    def _route(self, command: str) -> tuple[str, float]:
        # Keep existing fast regex route as the 'First Tier' (Latency optimization)
        cmd = command.lower().strip()
        if not cmd:
            return "conversational", 0.0

        # 0. TYPO CORRECTION: Fix common voice/typing errors
        cmd = " ".join(_correct_word(w) for w in cmd[:_MAX_ROUTE_CHARS].split())

        # 0.05. ADD-ON FEATURES (core/features/*): their own phrasings win over the generic rules
        try:
            from core import feature_registry
            hit = feature_registry.match(cmd)
            if hit:
                return hit
        except Exception:  # noqa: BLE001
            pass

        # 0.1. NATURAL LANGUAGE OVERRIDES: Regex patterns for conversational phrasing
        for pattern, intent, confidence in _NL_COMPILED:
            if pattern.search(cmd):
                return intent, confidence

        # 0.5. PERSONAL QUERY OVERRIDE: "tell me about X" should be conversational, not web search
        if cmd.startswith("tell me about") or cmd.startswith("who is") or cmd.startswith("what do you know about"):
            return "conversational", 0.9

        # 1. IMMEDIATE OVERRIDES
        if any(x in cmd for x in ["leetcode", "lead code", "leet code", "cheat code"]):
            return "search", 0.99

        # 1.25. LOCAL FILE SEARCH OVERRIDE
        if any(x in cmd for x in [
            "search my files", "search for in files", "search indexing",
            "recent documents", "what do my notes say", "find in my documents",
        ]):
            return "knowledge_search", 0.9

        # 1.45. SPECIAL CASE: JOB RESUME / RETRY / FIX BUILD
        if _hasw(cmd, ["resume", "retry", "continue", "fix", "recover"]) and _hasw(cmd, ["app", "build", "project", "job", "task"]) \
                and not _REMIND_LEAD.match(cmd):
            return "job_resume", 0.98

        # 1.5. SPECIAL CASE: WEB / SOFTWARE / APP DEVELOPMENT
        if _hasw(cmd, ["build", "create", "make", "generate", "code", "develop"]) and _hasw(cmd, ["website", "app", "project", "portfolio", "calendar", "calender", "callender", "service"]) \
                and not _REMIND_LEAD.match(cmd):
            if not _hasw(cmd, ["interface", "page", "form", "component"]):
                return "dev_build", 0.96

        # 1.55. SPECIAL CASE: MATH
        if any(x in cmd for x in ["plus", "minus", "times", "divided by", "multiplied by", "calculate", "math problem"]) and any(ch.isdigit() for ch in cmd):
            return "calc", 0.95

        # 2. SPECIAL CASE: FILE CREATION VS SEARCH
        if _hasw(cmd, ["create", "make", "pate", "paste", "write", "generate", "maek", "writ"]) and _hasw(cmd, ["folder", "directory", "file system", "document", "code", "script", "py", "file", "flder", "fldr"]):
            if _hasw(cmd, ["folder", "directory", "file system", "flder", "fldr"]):
                return "file_op", 0.95
            return "file_save", 0.95

        # 2.9 SPECIAL CASE: SLEEP TIMER
        if "sleep timer" in cmd or "sleep in" in cmd:
            return "media", 0.95

        # 3. SPECIAL CASE: MUSIC/SONGS
        yt_control_kw = ["full screen", "fullscreen", "next", "skip", "previous", "pause", "resume", "stop", "volume", "speed", "captions", "subtitle", "forward", "backward", "rewind", "show"]
        is_yt_control = any(y in cmd for y in yt_control_kw)
        if any(x in cmd for x in ["song", "music", "play "]) and not cmd.startswith("paste") and not is_yt_control:
            if any(x in cmd for x in ["volume", "sound", "spotify", "vlc", "mute"]):
                return "media", 0.9
            return "play_youtube", 0.85

        # 4. RULE: APP RECOGNITION
        launch_verbs = {"open", "launch", "run", "start", "close", "stop", "kill", "opn", "strt"}
        words = cmd.split()
        if len(words) <= 2:
            app_words = [w for w in words if w in Config.APPS]
            if app_words:
                non_app = [w for w in words if w not in Config.APPS]
                if not non_app or set(non_app) <= launch_verbs:
                    return "app_op", 1.0

        # 5. ROUTING BY PRIORITY
        sorted_intents = self._sorted_compiled
        matches = []
        for intent, compiled_triggers, priority in sorted_intents:
            for pattern, trigger in compiled_triggers:
                if pattern.search(cmd):
                    if intent == "calc" and trigger in _CALC_WEAK and not any(ch.isdigit() for ch in cmd):
                        continue
                    score = 0.8
                    if cmd == trigger:
                        score = 1.0
                    elif cmd.startswith(trigger):
                        score = 0.95
                    matches.append((intent, score, priority))
                    if priority <= 2 and score >= 0.9:
                        return intent, score

        if matches:
            matches.sort(key=lambda x: (x[2], -x[1]))
            return matches[0][0], matches[0][1]

        return "conversational", 0.0
