"""Second batch of canonical command families: everything else the dispatcher can do (coding, jobs, mail actions, browser tabs,
files, memory, utilities, modes). Same rule as templates.py: make_dataset keeps a command only if the keyword router maps it to
the stated intent, so every training target is executable.
"""
FILES2 = ["notes.txt", "draft.txt", "report.docx", "old.txt", "budget.xlsx", "todo.md", "main.py", "backup.zip"]
FUNCS = ["parse_config", "send_email", "login_user", "load_data", "handle_request"]
SHELL = ["npm install", "npm test", "pytest", "git status", "git pull", "python main.py", "pip list", "dir", "docker ps", "npm run build"]
CODE_TASKS = ["fix the failing tests in my project", "fix the bug in main.py", "refactor the login module", "add a dark mode toggle to my app",
              "implement user authentication in my flask app", "add input validation to the signup form", "optimize the slow database query",
              "write unit tests for the payment module", "migrate my project from javascript to typescript", "add pagination to the users page"]
TEXTS = ["hello world", "the quick brown fox", "flexie is great", "good morning team"]
HASHES = ["md5", "sha256", "base64"]
AMOUNTS = ["50 dollars", "120 dollars", "80 rupees", "200 rupees"]
COLORS = ["#ff5733", "#00ff00", "red", "navy blue"]
IMAGES = ["a sunset over mountains", "a cute robot", "a futuristic city", "a cat wearing glasses"]
YEARS = ["1999", "2001", "1995", "2005"]

SLOTS2 = dict(fname=FILES2, func=FUNCS, shell=SHELL, codetask=CODE_TASKS, text=TEXTS, hashalg=HASHES, amount=AMOUNTS, color=COLORS,
              image=IMAGES, year=YEARS)

FAMILIES2 = [
    # coding and jobs
    ("coding_agent", ["{codetask}"]),
    ("dev_explain", ["explain this code", "explain what this function does", "walk me through this code", "explain the selected code"]),
    ("local_code_search", ["search my code for {func}", "find where {func} is defined", "search my project for {func}", "grep my code for todo"]),
    ("run_command", ["run {shell}", "execute {shell}", "run the command {shell}"]),
    ("job_status", ["how is the project coming along", "is my build finished", "what is the job doing right now", "progress of the project", "is the project ready", "tell me the status of the project", "job status", "what is the status of my job", "how is the build going", "is the job done yet"]),
    ("job_cancel", ["abort the job", "kill the running build", "stop building", "cancel the job", "stop the current job", "cancel the build"]),
    ("job_pause", ["hold the job", "pause building", "pause the running job", "pause the job", "pause the build"]),
    ("job_resume", ["carry on with the job", "resume building", "restart the paused job", "resume the job", "continue the build"]),
    ("job_open", ["show me the finished project", "open the result of the job", "open the project that was built", "open the job output", "open the finished project", "open the build result"]),
    ("job_fix", ["fix the errors in the project", "the build failed fix it", "repair the failed job", "fix the job", "fix the build errors", "fix what went wrong in the job"]),
    ("job_undo", ["undo the last job", "revert the last build"]),
    # files
    ("file_delete", ["delete file {fname}", "remove the file {fname}", "delete {fname}"]),
    ("file_save", ["save the file", "save this as {fname}", "save my work"]),
    ("save_active", ["save the active window", "save the open document"]),
    ("pdf", ["summarize this pdf", "read this pdf", "open the pdf {fname}"]),
    ("clipboard_mgr", ["show clipboard history", "what is in my clipboard history", "show my clipboard history", "what did i copy earlier", "clear my clipboard history"]),
    ("clipboard", ["copy that to the clipboard", "paste from the clipboard", "copy this text"]),
    # browser
    ("browser_tab", ["open a new tab", "close this tab", "switch to the next tab", "go to the previous tab", "reopen the closed tab"]),
    ("browser_tabs", ["list my open tabs", "show all open tabs", "how many tabs are open"]),
    ("browser_extract", ["extract the text from this page", "read this page", "get the links from this page", "copy the text of this page"]),
    ("browser_search", ["search google for {topic}", "google {topic}", "search the browser for {topic}"]),
    # mail actions and reading
    ("mail_reply", ["reply saying thanks i will check", "respond to the last mail", "write a reply to the last email", "reply to the last email saying thanks", "reply to this mail", "reply to {person} saying i will be there"]),
    ("mail_forward", ["forward this mail to {person}", "forward the last email to {person}"]),
    ("mail_delete", ["delete the last email", "delete this mail", "trash the latest email"]),
    ("mail_draft", ["draft an email to {person} about {topic}", "save a draft to {person}", "draft a mail about the meeting"]),
    ("mail_archive", ["archive this mail", "archive the last email"]),
    ("mail_compose", ["compose a new mail", "write a new email", "start a new email to {person}"]),
    ("mail_mark_read", ["mark all mail as read", "mark this email as read"]),
    ("mail_folders", ["show my mailbox folders", "what folders do i have in my email", "list my mail folders", "show my email folders"]),
    ("mail_sent", ["show my sent mail", "what did i send yesterday", "show sent emails"]),
    ("mail_send_pending", ["send the pending mail", "yes send the draft", "send that email now"]),
    # memory and knowledge
    ("memory_system", ["remember that my birthday is in march", "remember i am allergic to peanuts", "remember that i prefer tea", "remember that i like black coffee", "remember my favourite color is blue", "forget what i told you about coffee"]),
    ("memory_search", ["what did i tell you about {topic}", "do you remember anything about {topic}", "what do you know about my {topic}"]),
    ("knowledge_search", ["search my notes for {topic}", "search my documents for {topic}", "find {topic} in my knowledge base"]),
    ("facts", ["fun fact please", "tell me something interesting", "tell me a fun fact", "give me a random fact", "tell me an interesting fact"]),
    ("quotes", ["inspire me with a quote", "give me a quote for today", "give me a motivational quote", "tell me a quote", "quote of the day"]),
    # utilities
    ("age_calc", ["how old am i if i was born in {year}", "calculate my age born in {year}"]),
    ("body_metrics", ["bmi for 80 kg and 180 cm", "am i overweight at 90 kg and 170 cm", "calculate my bmi", "what is my bmi at 70 kg and 175 cm"]),
    ("color_info", ["what color is {color}", "show me the color {color}", "convert {color} to rgb"]),
    ("hash_encoder", ["{hashalg} of {text}", "{hashalg} encode {text}", "hash {text} with {hashalg}"]),
    ("ip_lookup", ["what is my ip", "check my ip address", "tell me my ip address", "what is my ip address", "look up my ip", "show my public ip"]),
    ("json_fmt", ["format json", "beautify this json", "check if this json is valid", "format this json", "pretty print this json", "validate this json"]),
    ("lorem", ["generate lorem ipsum", "give me some placeholder text", "lorem ipsum 3 paragraphs"]),
    ("text_tools", ["uppercase {text}", "count the words in {text}", "reverse {text}", "make {text} lowercase"]),
    ("tip_calc", ["calculate tip on {amount}", "what is the tip on {amount}", "split the bill of {amount} between 4 people"]),
    ("uuid", ["make a uuid", "new uuid please", "create a unique id", "generate a uuid", "give me a random uuid"]),
    ("image_gen", ["generate an image of {image}", "draw {image}", "create a picture of {image}"]),
    ("image_download", ["download an image of {topic}", "download pictures of {topic}"]),
    ("notification", ["show a notification saying hello", "pop up a notification", "remind me with a notification", "send me a notification", "notify me when it is done", "show a desktop notification"]),
    # modes and system
    ("mode", ["hacker mode", "change mode", "switch to developer mode", "switch to focus mode", "change to minimal mode", "switch to hacker mode"]),
    ("dictation_mode", ["begin dictation", "i want to dictate", "turn off dictation", "start dictation", "start dictation mode", "stop dictation"]),
    ("meeting_mode", ["start meeting mode", "turn on meeting mode", "end meeting mode"]),
    ("vision_mode", ["turn on vision mode", "turn off vision mode", "start vision mode"]),
    ("open_web_ui", ["open the web dashboard", "show me the dashboard", "launch the web ui", "open the dashboard", "open the web ui", "show the web interface"]),
    ("close_web_ui", ["close the web interface", "hide the dashboard", "shut the web ui", "close the dashboard", "close the web ui"]),
    ("automation", ["show my automations", "list all automations", "run the backup automation", "create an automation to back up my documents every day", "list my automations", "run my morning automation"]),
    ("awareness", ["who are you", "what can you do", "what model are you using", "tell me about yourself", "what are your features"]),
    ("camera_capture", ["snap a photo", "use the camera to take a picture", "take a selfie", "take a photo", "take a picture with the webcam", "capture from the camera"]),
    ("undo", ["undo", "undo it", "take that back", "undo that", "undo the last action", "revert that"]),
    ("summarize", ["summarize the text i copied", "tl dr this page", "sum up this article for me", "summarize this article", "summarize this page", "give me a summary of this text"]),
    ("chat_app", ["open whatsapp and message {person} hello", "send {person} a message on telegram saying hi"]),
]
