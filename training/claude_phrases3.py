"""Claude-authored 'ask' and 'plan' examples: the two Laya kinds with the least data (2% and 4% of training rows).

  python -m training.claude_phrases3        writes training/data/extras8.jsonl   (rows: {intent, command, paraphrases})

ask  = an action request that is MISSING a detail the assistant needs (who, what time, which file, which app, what to say), so it
       must ask one short question instead of acting. Misreading these as 'act' is the costly mistake (it would act on a guess).
plan = several actions in a row, or a bigger project to build (needs step-by-step planning).
English only, no assistant name, a mix of casual / polite / impatient / very short / speech-recognition slips.
"""
from __future__ import annotations

import json

from training.make_dataset import DATA

ASK = [
    "send an email", "email my boss", "send a mail to the team", "write an email", "mail him", "message her", "text my friend", "send a whatsapp",
    "call someone", "call him now", "ring my brother", "set an alarm", "wake me up", "set a reminder", "remind me about the meeting", "remind me to call",
    "schedule a meeting", "book a meeting with the client", "put a meeting on my calendar", "add an event to my calendar", "create a calendar event",
    "set a timer", "start a timer", "open the file", "delete that file", "rename it", "move the file", "copy the document", "send the file", "attach the report",
    "play something", "play that song again", "play the next one by him", "open the app", "close that app", "launch it", "search for it", "look it up",
    "find the file i made", "open the folder", "share it with them", "forward this email", "reply to the email", "reply to him", "send it to her",
    "download the file", "upload it", "save this", "translate this", "convert it", "book a cab", "order food", "order it again", "buy it", "pay the bill",
    "transfer some money", "share my location", "send my location to him", "take a note", "write a note", "add it to my list", "add a task", "add an item to my todo list",
    "set the volume", "change the brightness", "set the temperature", "turn on the light", "start the build", "fix the bug", "make a website", "create an app",
    "set up a call", "invite them to the meeting", "send a message on telegram", "post it on twitter", "email the report to them", "remind me tomorrow",
    "wake me up early", "schedule it for later", "mail my teacher", "tell her i'm late", "let him know", "message the group", "send a text saying i'm coming",
    "send an email about the invoice", "book a table", "set an alarm for the morning", "remind me to take my medicine", "send the photos", "open my project",
]
PLAN = [
    "open chrome, search for python tutorials and then open the first result", "check my email and then summarize the unread ones",
    "open spotify, play lofi and set the volume to 30", "take a screenshot and then email it to my manager", "create a project folder and open it in vs code",
    "set an alarm for 6 am and remind me to pack my bag tonight", "search the web for the best laptops then save the top three in a note",
    "open youtube, find a cooking video and play it", "turn on do not disturb, close all apps and start a pomodoro",
    "download the report, rename it to final and send it to the team", "build me a weather app, run it and show it in the browser",
    "make a todo app with a login page, then test it and open it", "write a python script to rename my photos, run it, and tell me what changed",
    "find the biggest files in downloads and delete the old ones after asking me", "check the weather, then tell me what to wear and set a reminder",
    "open my calendar, find free time on friday and schedule a call", "read my latest email, draft a reply and show it to me before sending",
    "create a new website for my bakery with a menu page and a contact form", "set up a study plan for this week and put each session on my calendar",
    "go through my inbox, mark the newsletters as read and list what is left", "launch the meeting app, mute the mic and turn on the camera",
    "plan my morning: weather, news, then my first three calendar events", "search for flights to goa, compare the cheapest two and note the prices",
    "open github, find my latest repository and show me the open issues", "make a presentation outline about solar power and save it as a file",
    "clean up my desktop by moving old files into a folder called archive", "create a dashboard for my sales data and open it when it is ready",
    "start a screen recording, open the demo app and stop recording in 2 minutes", "back up my documents folder, then tell me how big the backup is",
    "write a short report on climate change, save it as a doc and email it to my teacher", "build a chat app with a login screen and test that it runs",
    "turn off the lights, lock the screen and set an alarm for 7", "look up the nearest pharmacy, open the map and text me the address",
    "organise my downloads by file type and tell me what moved", "do a full system check and then clean the temp files if disk is low",
    "open notepad, write a shopping list with milk eggs and bread, and save it", "find my last three screenshots, combine them into a pdf and email it",
    "create a budget tracker app with charts and run it", "open the browser, go to my bank site and read me the balance after i log in",
    "set up my workspace: open vs code, the terminal and the docs, then start music",
    "make a landing page for my startup, add a signup form and preview it", "check the news, pick the top three stories and summarise each in one line",
    "record a voice note, transcribe it and save the text", "write a function to parse csv files, add tests for it and run them",
    "first open settings, then turn on dark mode, and after that restart the app", "go to my downloads, unzip the latest file and open the folder",
    "plan a 3 day trip to chennai with places to visit and save it as a note", "monitor my battery and warn me when it drops under 20",
    "collect my meeting notes from today, summarise them and email the summary to the team", "build me a calculator website then host it locally and open it",
]


def main() -> None:
    rows = []
    for intent, items in (("ask", ASK), ("plan", PLAN)):
        for p in dict.fromkeys(items):
            rows.append({"intent": intent, "command": p, "paraphrases": [p]})
    (DATA / "extras8.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding="utf-8")
    print(f"extras8: {sum(r['intent'] == 'ask' for r in rows)} ask, {sum(r['intent'] == 'plan' for r in rows)} plan")


if __name__ == "__main__":
    main()
