"""Claude-authored paraphrases for the commands the Groq generator had not reached (rate limits).

  python -m training.claude_paraphrase2     writes training/data/paraphrased2_claude.jsonl  ({intent, command, paraphrases})

Only commands missing from paraphrased2.jsonl are covered. Slot-based commands (image subject, contact name) get wording
pools that are applied to their own slot value, so every detail of the command survives; the single-sentence commands
get hand-written variants. English only. Style mix: casual, polite, impatient, very short, indirect, with an occasional
speech-recognition slip. ``split`` merges this file with paraphrased2.jsonl.
"""
from __future__ import annotations

import json
import random
import re

from training.make_dataset import DATA

rnd = random.Random(11)

GEN = ["generate an image of {x}", "make me a picture of {x}", "i want an image of {x}", "can you draw {x} for me", "create an image of {x}",
       "draw me {x}", "paint {x}", "generate a picture of {x}", "show me an ai image of {x}", "could you make an image of {x} please",
       "gimme a picture of {x}", "render {x}", "make an image of {x}", "i'd like you to create {x} as a picture", "genrate an image of {x}",
       "produce an illustration of {x}", "whip up an image of {x}", "imagine {x} and draw it"]
DOWN = ["download an image of {x}", "download pictures of {x}", "get me an image of {x}", "save a picture of {x}", "grab some photos of {x}",
        "find and download an image of {x}", "can you download a picture of {x}", "i need an image of {x} downloaded", "fetch an image of {x}",
        "download a photo of {x}", "pull down a picture of {x}", "save an image of {x} to my pc", "get pictures of {x}", "dowload an image of {x}",
        "download me some images about {x}", "i want to download images of {x}", "grab me a pic of {x}", "download {x} images"]
WA = ["open whatsapp and message {x} hello", "send {x} a hello on whatsapp", "whatsapp {x} saying hello", "message {x} hello on whatsapp",
      "text {x} hello through whatsapp", "go to whatsapp and tell {x} hello", "can you whatsapp {x} hello", "say hello to {x} on whatsapp",
      "launch whatsapp and send {x} a hello", "ping {x} on whatsapp with hello", "send a whatsapp to {x} that says hello",
      "open whats app and message {x} hello", "drop {x} a hello message on whatsapp", "use whatsapp to message {x} hello"]
TG = ["send {x} a message on telegram saying hi", "telegram {x} hi", "message {x} on telegram and say hi", "tell {x} hi on telegram",
      "text {x} hi through telegram", "can you send {x} hi on telegram", "ping {x} on telegram with hi", "open telegram and message {x} hi",
      "say hi to {x} on telegram", "send a telegram to {x} that says hi", "drop {x} a hi on telegram", "use telegram to tell {x} hi",
      "telegram message to {x}: hi", "send hi to {x} via telegram"]

SINGLE = {
    "send me a notification": ["notify me", "give me a notification", "push a notification to me", "show me a notification", "i want a notification",
                               "can you send a notification", "pop up a notification", "send a notification now"],
    "notify me when it is done": ["tell me when it is finished", "let me know when it's done", "ping me when it completes", "alert me once it is done",
                                  "notify me once that finishes", "give me a heads up when it's complete", "buzz me when done", "i want to know as soon as it is done"],
    "hacker mode": ["switch on hacker mode", "go hacker mode", "enable hacker mode", "hacker mode on", "i want hacker mode", "put yourself in hacker mode",
                    "activate hacker mode", "be a hacker now"],
    "change mode": ["switch the mode", "i want to change the mode", "change your mode", "switch modes", "can you change modes", "let me pick a different mode",
                    "change the assistant mode", "mode change please"],
    "switch to developer mode": ["developer mode please", "go to developer mode", "enable developer mode", "dev mode on", "turn on developer mode",
                                 "i want developer mode", "put me in developer mode", "change to developer mode"],
    "change to minimal mode": ["minimal mode please", "go minimal", "switch to minimal mode", "enable minimal mode", "minimal mode on",
                               "i want minimal mode", "put yourself in minimal mode", "make it minimal mode"],
    "switch to hacker mode": ["hacker mode please", "go to hacker mode", "change to hacker mode", "enable hacker mode now", "turn on hacker mode",
                              "i want to use hacker mode", "set hacker mode", "move to hacker mode"],
    "begin dictation": ["start taking dictation", "i want to dictate", "let me dictate", "open dictation", "dictation on", "get ready for dictation",
                        "i'm going to dictate something", "type what i say"],
    "start dictation": ["begin dictating", "start dictating", "dictation start", "turn dictation on", "i'd like to dictate", "start typing what i say",
                        "activate dictation", "take dictation now"],
    "start dictation mode": ["turn on dictation mode", "enable dictation mode", "dictation mode on", "go into dictation mode", "switch to dictation mode",
                             "put yourself in dictation mode", "i want dictation mode", "activate dictation mode"],
    "stop dictation": ["end dictation", "stop dictating", "dictation off", "turn off dictation", "that's enough dictation", "finish dictation",
                       "stop typing what i say", "i'm done dictating"],
    "start meeting mode": ["begin meeting mode", "meeting mode on", "enable meeting mode", "i'm starting a meeting, go to meeting mode", "switch to meeting mode",
                           "go into meeting mode", "activate meeting mode", "start listening to my meeting"],
    "turn on meeting mode": ["switch on meeting mode", "enable meeting mode please", "meeting mode please", "put yourself in meeting mode", "i have a meeting, meeting mode on",
                             "set meeting mode", "activate meeting mode now", "go to meeting mode"],
    "end meeting mode": ["stop meeting mode", "meeting mode off", "turn off meeting mode", "the meeting is over, end meeting mode", "leave meeting mode",
                         "finish meeting mode", "disable meeting mode", "exit meeting mode"],
    "turn on vision mode": ["switch on vision mode", "enable vision mode", "vision mode on", "activate vision mode", "put yourself in vision mode",
                            "i want vision mode", "go to vision mode", "start seeing my screen"],
    "turn off vision mode": ["switch off vision mode", "disable vision mode", "vision mode off", "deactivate vision mode", "stop vision mode",
                             "exit vision mode", "leave vision mode", "stop looking at my screen"],
    "start vision mode": ["begin vision mode", "launch vision mode", "go into vision mode", "enter vision mode", "kick off vision mode",
                          "vision mode start", "start up vision mode", "i want you to see now, vision mode"],
    "open the web dashboard": ["pull up the web dashboard", "show me the web dashboard", "bring up the dashboard on the web", "take me to the web dashboard",
                               "open web dashboard please", "can you open the web dashboard", "launch the web dashboard", "web dashboard open"],
    "launch the web ui": ["start the web ui", "open up the web ui", "bring up the web ui", "run the web ui", "fire up the web ui", "launch web ui please",
                          "web ui launch", "show the web ui"],
    "open the dashboard": ["pull up the dashboard", "show me the dashboard", "dashboard please", "bring up my dashboard", "take me to the dashboard",
                           "can you open the dashboard", "open dashboard", "launch the dashboard"],
    "open the web ui": ["open web ui", "bring up the web ui", "show the web ui", "open the web interface", "web ui please", "launch the web ui for me",
                        "let me see the web ui", "pull up the web ui"],
    "show the web interface": ["open the web interface", "bring up the web interface", "display the web interface", "let me see the web interface",
                               "pull up the web interface", "web interface please", "launch the web interface", "can you show me the web interface"],
    "close the web interface": ["shut the web interface", "close web interface", "close down the web interface", "hide the web interface",
                                "exit the web interface", "web interface off", "dismiss the web interface", "close the web ui window"],
    "close the dashboard": ["shut the dashboard", "close dashboard", "hide the dashboard", "dismiss the dashboard", "exit the dashboard", "dashboard off",
                            "close down the dashboard", "get rid of the dashboard"],
    "close the web ui": ["close web ui", "shut the web ui", "hide the web ui", "exit the web ui", "dismiss the web ui", "web ui off", "close down the web ui",
                         "turn off the web ui"],
    "show my automations": ["what automations do i have", "display my automations", "let me see my automations", "which automations are set up",
                            "pull up my automations", "my automations please", "show me what automations i have", "open my automations"],
    "run the backup automation": ["start the backup automation", "kick off the backup automation", "execute the backup automation", "trigger the backup automation",
                                  "run my backup automation", "do the backup automation now", "launch the backup automation", "fire the backup automation"],
    "list my automations": ["list all my automations", "give me a list of my automations", "what automations are there", "read out my automations",
                            "enumerate my automations", "tell me my automations", "show all automations", "automations list"],
    "run my morning automation": ["start my morning automation", "trigger the morning automation", "execute my morning automation", "kick off the morning automation",
                                  "do my morning automation", "launch the morning automation", "run the morning routine automation", "fire my morning automation"],
    "who are you": ["who r u", "what are you", "who am i talking to", "introduce yourself", "what's your name", "tell me who you are",
                    "who are you exactly", "say who you are"],
    "what can you do": ["what are you able to do", "what do you do", "what are your abilities", "how can you help me", "what can you help with",
                        "tell me what you can do", "what are you capable of", "what all can you do"],
    "what model are you using": ["which model are you", "what model do you run on", "which ai model powers you", "what llm are you using",
                                 "what's your model", "which model is this", "what brain are you using", "tell me the model you use"],
    "tell me about yourself": ["describe yourself", "say something about yourself", "talk about yourself", "introduce yourself to me", "who are you and what do you do",
                               "give me an intro about you", "i want to know about you", "tell me about you"],
    "what are your features": ["list your features", "what features do you have", "tell me your features", "what are you good at", "what are your capabilities",
                               "which features do you support", "show me what you can do", "give me a list of your features"],
    "use the camera to take a picture": ["take a picture with the camera", "snap a photo using the camera", "use the webcam to take a picture", "capture a picture with my camera",
                                         "take a pic with the camera", "open the camera and take a photo", "camera take a picture", "grab a photo with the camera"],
    "take a photo": ["snap a photo", "take a picture", "take a pic", "click a photo", "capture a photo", "can you take a photo", "photo please", "shoot a photo"],
    "undo": ["undo please", "can you undo", "go back", "undo the last thing", "reverse it", "cancel that and go back", "undo the last action", "oops undo"],
    "undo it": ["undo it please", "please undo it", "reverse it", "revert it", "take it back", "undo this", "can you undo it", "just undo it"],
    "take that back": ["take it back", "i take that back", "reverse that", "put it back", "undo what you just did", "take back that action", "revert what you did", "cancel what you just did"],
    "undo that": ["undo that please", "please undo that", "can you undo that", "reverse that", "revert that please", "go back on that", "undo that last one", "undo what you did"],
    "revert that": ["revert it", "revert that please", "revert that change", "roll that back", "roll back that action", "change it back", "put that back how it was", "revert the last change"],
    "summarize the text i copied": ["summarise the text i copied", "summarize what i copied", "give me a summary of the copied text", "sum up the text on my clipboard",
                                    "summarize my clipboard", "tldr the text i copied", "shorten the text i copied", "what's the gist of the text i copied"],
    "summarize this article": ["summarise this article", "give me a summary of this article", "sum up this article", "tldr this article", "what's this article about",
                               "can you summarize the article", "shorten this article for me", "boil this article down"],
    "give me a summary of this text": ["summarize this text", "summarise this text", "sum up this text", "tldr this text", "can you summarize this text",
                                       "i need a summary of this text", "shorten this text", "what's the gist of this text"],
}

SUBJECTS = {"image_gen": GEN, "image_download": DOWN}
NAME_RX = re.compile(r"^(?:open whatsapp and message (?P<w>.+?) hello|send (?P<t>.+?) a message on telegram saying hi)$")
OF_RX = re.compile(r"^(?:generate an image of|draw|create a picture of|download an image of|download pictures of)\s+(?P<x>.+)$")


def build() -> list[dict]:
    rows = [json.loads(x) for x in (DATA / "canonical2.jsonl").read_text(encoding="utf-8").splitlines()]
    done = {json.loads(x)["command"] for x in (DATA / "paraphrased2.jsonl").read_text(encoding="utf-8").splitlines()}
    out = []
    for r in rows:
        if r["command"] in done:
            continue
        cmd, intent = r["command"], r["intent"]
        ph: list[str] = []
        if cmd in SINGLE:
            ph = list(SINGLE[cmd])
        elif intent in SUBJECTS and (m := OF_RX.match(cmd)):
            ph = [t.format(x=m["x"]) for t in rnd.sample(SUBJECTS[intent], 8)]
        elif intent == "agent_task" and (m := NAME_RX.match(cmd)):
            who, pool = (m["w"], WA) if m["w"] else (m["t"], TG)
            ph = [t.format(x=who) for t in rnd.sample(pool, 8)]
        ph = [p for p in dict.fromkeys(ph) if p.lower() != cmd.lower()]
        if ph:
            out.append({**r, "paraphrases": ph})
    return out


if __name__ == "__main__":
    rows = build()
    (DATA / "paraphrased2_claude.jsonl").write_text("".join(json.dumps(r) + chr(10) for r in rows), encoding="utf-8")
    print("wrote", len(rows), "commands")
