"""Canonical command families for the fine-tuning set.

Each family: (intent, [templates with {slots}]). A canonical command is a phrase the keyword router already understands;
``make_dataset.py`` keeps only the ones the router really maps to the stated intent, so every training target is executable.
"""
APPS = ["notepad", "chrome", "calculator", "spotify", "vs code", "word", "excel", "edge", "file explorer", "task manager", "paint", "terminal", "whatsapp", "vlc", "settings"]
CITIES = ["delhi", "mumbai", "chennai", "bangalore", "london", "new york", "hyderabad", "pune", "tokyo", "paris"]
SONGS = ["despacito", "believer", "kesariya", "shape of you", "lofi beats", "arijit singh songs", "imagine dragons", "morning ragas", "blinding lights", "thunder"]
TOPICS = ["solar panels", "electric cars", "python decorators", "machine learning", "the stock market", "healthy breakfast ideas", "best laptops 2026", "climate change", "react hooks", "space tourism"]
PEOPLE = ["ravi", "mom", "dhanush", "priya", "john", "the team", "my boss", "anita"]
NOTES = ["buy milk", "call the bank tomorrow", "submit the report", "pick up the parcel", "water the plants", "book train tickets"]
TIMES = ["5 pm", "6 am", "7:30 am", "9 pm", "noon", "8 am", "10 minutes", "an hour"]
NUMS = ["12 times 19", "15 percent of 240", "256 divided by 8", "sqrt of 144", "45 plus 78", "2 to the power 10"]
URLS = ["github.com", "youtube.com", "gmail.com", "stackoverflow.com", "linkedin.com", "wikipedia.org"]
WORDS = ["serendipity", "ephemeral", "ubiquitous", "ambiguous", "resilient"]
LANGS = ["hindi", "tamil", "french", "spanish", "german", "japanese"]
PROJECTS = ["a todo web app", "a portfolio website", "a weather dashboard", "a calculator in python", "a landing page for my bakery", "a chat app"]
VOL = ["20", "40", "60", "80", "100", "10"]

FAMILIES = [
    ("app_op", ["open {app}", "launch {app}", "close {app}", "switch to {app}", "start {app}"]),
    ("media", ["set volume to {vol}", "mute", "unmute", "volume up", "volume down", "brightness {vol}", "pause", "resume"]),
    ("power", ["lock the screen", "lock my pc", "put the pc to sleep", "restart the computer"]),
    ("status", ["system status", "what's my battery", "how is my pc doing"]),
    ("weather", ["what's the weather in {city}", "weather in {city}", "will it rain in {city} today", "weather forecast for {city}"]),
    ("news", ["news today", "latest news", "tech news", "show me the headlines"]),
    ("mail_check", ["check my mail", "any new emails", "check my inbox"]),
    ("mail_count", ["how many unread mails", "how many unread emails do i have"]),
    ("mail_read", ["read my latest mail", "read the last email"]),
    ("mail_summarize", ["summarize my latest mail", "summarize my inbox"]),
    ("mail_search", ["search my mail for {topic}", "find the mail about {topic}"]),
    ("mail_send", ["send an email to {person} saying hello", "email {person} that i will be late"]),
    ("research", ["search the web for {topic}", "research {topic}", "look up {topic} online"]),
    ("wiki", ["wikipedia {topic}", "look up {topic} on wikipedia"]),
    ("play_youtube", ["play {song} on youtube", "play {song}"]),
    ("youtube", ["next song", "pause the video", "fullscreen the video"]),
    ("remind_me", ["set a reminder to {note} at {time}", "remind me to {note} at {time}"]),
    ("alarm", ["set an alarm for {time}", "wake me up at {time}"]),
    ("calc", ["calculate {num}", "what is {num}", "{num}"]),
    ("convert", ["convert 5 miles to km", "convert 100 usd to inr", "how many cm in 3 feet"]),
    ("take_note", ["take a note {note}", "note down {note}"]),
    ("todo_list", ["add {note} to my todo list", "show my todo list"]),
    ("list_reminders", ["show my reminders", "what are my reminders"]),
    ("jokes", ["tell me a joke", "make me laugh"]),
    ("translate", ["translate good morning to {lang}", "how do you say thank you in {lang}"]),
    ("dictionary", ["define {word}", "meaning of {word}"]),
    ("pomodoro", ["start a pomodoro", "start the focus timer"]),
    ("vision_analyze", ["what is on my screen", "describe my screen"]),
    ("vision_capture", ["take a screenshot", "capture my screen"]),
    ("browser_navigate", ["open {url}", "go to {url}", "navigate to {url}"]),
    ("browser_control", ["scroll down", "scroll up", "click the first link"]),
    ("file_op", ["create a folder called {topic_slug}", "make a new folder named projects"]),
    ("file_rename", ["rename draft.txt to final.txt", "rename notes.txt to ideas.txt"]),
    ("dev_build", ["build {project}", "create {project}", "make {project}"]),
    ("code_gen", ["write a python script to rename files", "write a javascript function to sort an array"]),
    ("password", ["generate a password", "give me a strong password"]),
    ("qr_code", ["make a qr code for {url}"]),
    ("comm", ["whatsapp {person} hello", "message {person} on whatsapp that i am on my way"]),
]
