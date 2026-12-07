"""Hand-written (Claude-authored) phrases for the intents the template and Groq generators cover thinly.

  python -m training.claude_phrases          writes training/data/extras5.jsonl   (rows: {intent, command, paraphrases})

A second author adds variety the other generators lack. English only, no assistant names. Each intent has one canonical
command; it is kept only if the keyword router maps it to that intent, so the translator's target is always executable.
Wordings mix casual, polite, impatient, very short, indirect and speech-recognition slips.
"""
from __future__ import annotations

import json

from training.make_dataset import DATA

P = {
    "job_cancel": ("cancel the job", [
        "cancel the build", "stop that job", "abort the build please", "kill the job", "cancel what you are building", "stop building it", "i changed my mind cancel the job",
        "terminate the running job", "halt the build right now", "cancle the job", "drop the build", "stop the project build", "scrap the job", "end the job now"]),
    "job_pause": ("pause the job", [
        "pause the build", "hold the job for a while", "pause what you are building", "put the job on hold", "pause that for now", "freeze the build for a minute",
        "pause the project build", "can you pause the job", "wait with the build", "pause the running job please", "hold on the build", "paws the job"]),
    "job_resume": ("resume the job", [
        "resume the build", "continue the job", "carry on with the build", "start the paused job again", "unpause the build", "go on with the job",
        "keep building", "continue what you were building", "resume that job please", "restart the paused build", "pick the build back up", "resume building"]),
    "job_status": ("job status", [
        "what is the job status", "how is the build going", "is the project done", "is my project ready", "how far along is the build", "tell me the status of the build",
        "has the build finished", "any progress on the job", "is the job still running", "what is the job doing", "check on my project", "status of the project please",
        "how long until the build is done", "did the build finish yet"]),
    "job_fix": ("fix the build errors", [
        "fix the build", "the build failed can you fix it", "fix the errors in the build", "repair the failed job", "fix what broke in the project",
        "try fixing the build again", "the project has errors fix them", "debug the failed build", "can you fix the failed job", "make the build pass",
        "solve the build errors", "fix the job errors"]),
    "job_open": ("open the finished project", [
        "open the finished project", "show me what you built", "open the build result", "let me see the project you made", "open the output of the job",
        "open what was built", "show the finished app", "launch the project you built", "open the result", "take me to the finished project",
        "open the generated project folder", "show the output of the build"]),
    "mail_folders": ("list my mail folders", [
        "show my email folders", "what folders are in my inbox", "list the folders in my mailbox", "show me all my mail folders", "what mail folders do i have",
        "display my mailbox folders", "which folders does my email have", "give me the list of mail folders", "open my mail folder list", "mail folders"]),
    "mail_sent": ("show my sent mail", [
        "show sent emails", "what did i send recently", "open my sent folder", "check my sent items", "show the mails i sent", "list my sent emails",
        "what emails have i sent today", "read my sent mail", "show what i sent yesterday", "sent mail please"]),
    "mail_reply": ("reply to the last email saying thanks", [
        "reply to the last mail", "answer the last email saying i will join", "reply saying thank you", "respond to that email with ok", "write back to the last email",
        "reply to this email saying got it", "send a reply to the latest mail saying thanks", "reply to the email and say i will do it tomorrow",
        "respond to the latest email saying noted", "reply with a thanks"]),
    "notification": ("send me a notification", [
        "show a notification", "give me a desktop notification", "pop a notification on my screen", "notify me", "show me a notification saying done",
        "send a desktop alert", "alert me with a notification", "trigger a notification now", "create a notification that says hello", "ping me with a notification"]),
    "camera_capture": ("take a photo", [
        "take a picture", "snap a photo with the camera", "use the webcam to take a picture", "click a photo", "take a selfie", "capture a photo from the camera",
        "take a pic", "take a photo with my webcam", "open the camera and take a picture", "photo please", "grab a picture from the webcam"]),
    "ip_lookup": ("what is my ip address", [
        "tell me my ip", "show my ip address", "what's my public ip", "check my ip", "what ip am i on", "find my ip address",
        "look up my ip address", "which ip address is this pc using", "give me my external ip", "my ip please"]),
    "json_fmt": ("format this json", [
        "pretty print this json", "beautify this json", "validate this json", "is this json valid", "clean up this json", "indent this json",
        "format the json i copied", "make this json readable", "check this json for errors", "prettify the json"]),
    "uuid": ("generate a uuid", [
        "make me a uuid", "give me a random uuid", "create a unique id", "new uuid please", "i need a uuid", "generate a random id",
        "produce a uuid", "get me a fresh uuid", "uuid please", "make a unique identifier"]),
    "lorem": ("generate lorem ipsum", [
        "give me some lorem ipsum", "i need placeholder text", "write some dummy text", "lorem ipsum please", "generate filler text", "make 2 paragraphs of lorem ipsum",
        "give me dummy text for my design", "placeholder text please", "create some lorem ipsum text", "fill text for a mockup"]),
    "body_metrics": ("calculate my bmi", [
        "what is my bmi", "bmi for 70 kg and 175 cm", "calculate bmi at 65 kg and 170 cm", "am i underweight at 50 kg and 170 cm", "work out my body mass index",
        "check my bmi for 82 kg and 180 cm", "bmi calculator", "tell me my bmi", "what's the bmi for 90 kg and 175 cm"]),
    "facts": ("tell me a fun fact", [
        "give me a random fact", "tell me something interesting", "fun fact please", "say a fact", "i want to learn something new tell me a fact",
        "tell me an interesting fact", "share a cool fact", "random fact", "do you know any fun facts", "surprise me with a fact"]),
    "quotes": ("give me a motivational quote", [
        "tell me a quote", "inspire me", "quote of the day", "give me an inspiring quote", "i need some motivation give me a quote", "say a famous quote",
        "motivate me with a quote", "share a quote", "a quote please", "give me some words of wisdom"]),
    "undo": ("undo that", [
        "undo", "undo the last thing", "revert that", "take that back", "undo my last action", "go back to before", "cancel the last action",
        "i didn't mean that undo it", "undo it", "reverse that"]),
    "open_web_ui": ("open the dashboard", [
        "open the web ui", "show the dashboard", "open the web dashboard", "launch the web interface", "open flexie dashboard", "bring up the dashboard",
        "open the control panel in the browser", "show me the web ui", "open the web page for you", "start the web ui"]),
    "close_web_ui": ("close the dashboard", [
        "close the web ui", "hide the dashboard", "close the web interface", "shut the dashboard", "close the web dashboard", "turn off the web ui",
        "exit the dashboard", "close the control panel page"]),
    "dictation_mode": ("start dictation", [
        "start dictation mode", "begin dictation", "i want to dictate", "turn on dictation", "dictation on", "stop dictation", "end dictation mode",
        "switch off dictation", "let me dictate", "turn dictation off"]),
    "meeting_mode": ("start meeting mode", [
        "turn on meeting mode", "i am joining a meeting switch to meeting mode", "enable meeting mode", "meeting mode on", "end meeting mode", "turn off meeting mode",
        "stop meeting mode", "go into meeting mode", "activate meeting mode", "i am in a meeting now"]),
    "vision_mode": ("turn on vision mode", [
        "start vision mode", "enable vision mode", "vision mode on", "turn off vision mode", "stop vision mode", "switch on vision mode",
        "open vision mode", "activate the vision mode", "disable vision mode", "vision mode please"]),
    "mode": ("switch to developer mode", [
        "developer mode", "go to developer mode", "change to hacker mode", "focus mode please", "switch to minimal mode", "use professional mode",
        "change mode to focus", "turn on developer mode", "set the mode to hacker", "switch modes to minimal"]),
    "summarize": ("summarize this article", [
        "summarize this page", "give me a summary of this", "sum this up", "tldr this page", "summarize what is on this page", "short summary of this article please",
        "summarise this text", "make this shorter for me", "can you summarize this", "summary of the page"]),
    "memory_system": ("remember that i like black coffee", [
        "remember my favourite color is green", "remember that i am allergic to peanuts", "remember i prefer morning meetings", "note that my sister's birthday is in june",
        "please remember i drink tea not coffee", "remember that i work from home on fridays", "keep in mind that i am vegetarian", "remember my locker number is 42",
        "forget what i said about coffee", "remember my usual order is a latte"]),
    "automation": ("list my automations", [
        "show my automations", "what automations do i have", "run my morning automation", "create an automation to back up my documents every day",
        "run the backup automation", "set up an automation for my reports", "show all automations", "list all my routines", "start my daily automation"]),
    "clipboard_mgr": ("show my clipboard history", [
        "what did i copy earlier", "show clipboard history", "list my copied items", "what is in my clipboard history", "clear my clipboard history",
        "show the last things i copied", "open clipboard history", "clipboard history please"]),
    "awareness": ("who are you", [
        "what can you do", "tell me about yourself", "what are your features", "what model are you using", "introduce yourself", "what are you capable of",
        "what do you do", "which model are you", "tell me what you can do for me", "what's your name and what do you do"]),
}


def main() -> None:
    from core.router import IntentRouter
    router = IntentRouter()
    rows, bad = [], []
    for intent, (canon, phrases) in P.items():
        got = router.route(canon)[0]
        if got != intent:
            bad.append((intent, canon, got))
            continue
        rows.append({"intent": intent, "command": canon, "paraphrases": list(dict.fromkeys(phrases))})
    (DATA / "extras5.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding="utf-8")
    print(f"extras5: {len(rows)} intents, {sum(len(r['paraphrases']) for r in rows)} phrases; canonical not confirmed by the router: {bad}")


if __name__ == "__main__":
    main()
