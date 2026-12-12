import re
import threading
import urllib.parse


def _wm(word: str, text: str) -> bool:
    """Word-boundary match — 'stop' won't hit 'stopwatch'."""
    return bool(re.search(r'\b' + re.escape(word) + r'\b', text))


def _has_word(text: str, words) -> bool:
    """Whole-word check: 'happy birthday' does not contain the word 'app', 'the code of silence' still has 'code'."""
    return any(_wm(w, text) for w in words)


# "next", "skip", "play next song", "skip this track": a skip only when that is the whole request.
# "play next to me by imagine dragons" / "play skip to my lou" are songs, not skips.
_SKIP_ONLY = re.compile(
    r"^(?:please\s+)?(?:play\s+(?:the\s+)?)?(?:next|skip|kip)(?:\s+(?:to\s+the\s+next\s+)?(?:song|track|video|one|it|this(?:\s+(?:song|track|video|one))?))?"
    r"(?:\s+(?:please|now|on\s+youtube))?\s*[.!]?$")


def handle_play_youtube(orch, c):
    import threading

    if _has_word(c, ["app", "apps", "build", "task", "project", "code"]) and not re.match(r"^(?:play|listen\s+to)\b", c):
        return False
    if _SKIP_ONLY.match(c.strip()):
        orch.speak("Skipping to the next track.")
        orch.speak(orch.yt.control_player("next"))
        return True

    clean_c = re.sub(r"^(play|search|open|start|watch|find)\s+", "", c).strip()
    clean_c = re.sub(r"\b(on youtube|on results|in youtube|from youtube|on yt)\b", "", clean_c).strip()
    clean_c = re.sub(r"\s+(on|it|now|for me)$", "", clean_c).strip()
    clean_c = re.sub(r"\b(the|a|some)\b", "", clean_c).strip()

    if not clean_c and orch.ctx.last_query:
        clean_c = orch.ctx.last_query

    if clean_c:
        orch.ctx.update(query=clean_c, engine="youtube", yt_query=clean_c)
        # Acknowledge immediately — don't block TTS on Playwright startup
        orch.speak(f"Playing {clean_c} on YouTube.")

        def _play_bg():
            try:
                result = orch.yt.play_video(clean_c)
                if result:
                    orch.speak(result)
                from core import ui_events
                ui_events.media(orch, clean_c, "playing")
                if hasattr(orch, "voice") and orch.voice:
                    orch.voice.suppress_asr = True
            except Exception as e:
                import logging
                logging.debug("YouTube play background error: %s", e)

        t = threading.Thread(target=_play_bg, daemon=True)
        t.start()
        t.join(timeout=0.05)
    else:
        orch.speak("What would you like me to play on YouTube?")
    return True


def handle_youtube(orch, c):
    if _has_word(c, ["app", "apps", "build", "task", "project", "code", "folder", "directory", "download", "named", "file"]) \
            and not re.match(r"^(?:play|listen\s+to|watch)\b", c):
        return False
    if any(x in c for x in ["skip ad", "skip the ad", "skip the add", "kip ad", "kip the ad"]):
        orch.speak("Attempting to skip advertisement.")
        res = orch.yt.skip_ad()
        orch.speak(res)
        return True

    # "play next song" / "skip next" — must be caught before "play" maps to pause
    if _SKIP_ONLY.match(c.strip()) or re.fullmatch(r"(?:skip|next)\s+(?:song|track|video)\s+on\s+youtube", c.strip()):
        orch.speak(orch.yt.control_player("next"))
        return True

    # Advanced Controls — use word-boundary matching so "stopwatch" ≠ "stop"
    yt_actions = {
        "pause": ["pause video", "halt video", "resume video"],
        "fullscreen": ["fullscreen", "full screen", "maximize"],
        "theatre": ["theatre", "theater", "wide"],
        "captions": ["caption", "subtitle", "cc "],
        "speed up": ["fast", "speed up"],
        "slow down": ["slow"],
        "reset speed": ["normal speed", "reset speed"],
        "forward": ["forward", "ahead"],
        "backward": ["backward", "rewind", "go back"]
    }

    for act, triggers in yt_actions.items():
        if any(_wm(t, c) for t in triggers):
            if not orch.yt.is_session_active():
                orch.speak("No YouTube video that I started is playing, so there is nothing to control.")
                return True
            # Re-enable mic on pause so user can still give commands
            if act == "pause" and hasattr(orch, "voice") and orch.voice:
                orch.voice.suppress_asr = False
            orch.speak(orch.yt.control_player(act))
            if act in ("pause", "resume", "play", "close", "stop"):
                from core import ui_events
                ui_events.media(orch, getattr(orch.ctx, "last_query", "") or "",
                                {"pause": "paused", "close": "stopped", "stop": "stopped"}.get(act, "playing"))
            return True

    # "close the song" / "end the music" means stop playback, not close the tab
    if re.fullmatch(r"(?:please\s+)?(?:close|kill|end|turn\s+off|switch\s+off|shut)\s+(?:down\s+)?(?:the\s+|this\s+|that\s+)?(?:song|music|video|track)\W*", c.strip()):
        c = "stop song"
    # "play in full screen" / "full screen": a player control
    if re.search(r"\bfull\s*screen\b", c):
        orch.speak(orch.yt.control_player("fullscreen") if orch.yt.is_session_active() else "No YouTube video of mine is playing to make full screen.")
        return True

    # "what song is this", "what is the song name you are playing": answer from the player, never search for the sentence
    if re.search(r"\b(?:what|which)\b.*\b(?:song|music|track|video)\b|\bnow\s+playing\b|\bsong\s+name\b", c) and             re.search(r"\b(?:playing|this|name|now)\b", c) and not re.search(r"\b(?:play|search|find|watch)\s+", c):
        orch.speak(orch.yt.get_video_info() if orch.yt.is_session_active() else "Nothing from YouTube is playing that I started.")
        return True

    # "close the youtube tab" / "close u tube": close it, never search for the sentence
    if _wm("close", c) and re.search(r"\b(?:youtube|yt|u tube|you tube|tab|video)\b", c):
        if orch.yt.is_session_active():
            orch.speak(orch.yt.control_player("close"))
            from core import ui_events
            ui_events.media(orch, "", "stopped")
        else:
            orch.speak("There is no YouTube tab open that I started.")
        return True

    # "stop song", "pause the music", "stop the song on youtube": control the player, never search for the words
    if any(_wm(x, c) for x in ["stop", "pause", "halt", "resume", "continue"]) and not re.search(r"\b(?:search|find|watch|look up)\b", c):
        if orch.yt.is_session_active() or orch.ctx.active_engine == "youtube":
            if hasattr(orch, "voice") and orch.voice:
                orch.voice.suppress_asr = False
            resume = any(_wm(x, c) for x in ["resume", "continue"])
            orch.speak(orch.yt.control_player("resume" if resume else "pause"))
            from core import ui_events
            ui_events.media(orch, getattr(orch.ctx, "last_query", "") or "", "playing" if resume else "paused")
        else:
            from engines.system import SystemCtrl
            SystemCtrl.media("play")                      # nothing of ours is playing: the Windows play/pause key reaches any player
            orch.speak("Sent play and pause to your media player.")
        return True

    # Use same refined cleaning for search
    clean_c = re.sub(r"^(play|search|open|start|watch|find|show)\s+", "", c).strip()
    clean_c = re.sub(r"\b(on youtube|in youtube|on yt)\b", "", clean_c).strip()

    if not clean_c and orch.ctx.last_query:
        clean_c = orch.ctx.last_query

    is_explicit_yt = any(w in c for w in ["youtube", "yt"]) or any(c.startswith(p) for p in ["search ", "find ", "watch ", "look up "])
    if clean_c and is_explicit_yt:
        orch.ctx.update(query=clean_c, engine="youtube", yt_query=clean_c)
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_c)}"
        orch.speak(f"Opening YouTube search for {clean_c}.")
        orch.browser.navigate(url)
        return True
    return False


def _parse_sleep_minutes(text):
    total = 0
    for v, unit in re.findall(r"(\d+)\s*(min(?:ute)?s?|hrs?|hours?)\b", text):
        total += int(v) * (60 if unit.startswith("h") else 1)
    if total:
        return total
    if "half an hour" in text or "half hour" in text:
        return 30
    if "one hour" in text:
        return 60
    return None


def handle_sleep_timer(orch, c):
    old = getattr(orch, "_sleep_timer", None)
    if re.search(r"\b(?:cancel|stop|remove|clear|turn\s+off|delete)\b", c):
        if old is not None:
            old.cancel()
            orch._sleep_timer = None
            orch.speak("Sleep timer cancelled.")
        else:
            orch.speak("There is no sleep timer running.")
        return True
    mins = _parse_sleep_minutes(c)
    if not mins:
        orch.speak("For how long? Say 'sleep timer for 30 minutes'.")
        return True
    if old is not None:                          # a new timer replaces the old one instead of piling up
        old.cancel()

    def _stop():
        orch._sleep_timer = None
        try:
            orch.music.stop()
        except Exception:
            pass
        try:
            orch.yt.control_player("pause")
        except Exception:
            pass
        orch.speak("Sleep timer ended. Playback stopped.")
    t = threading.Timer(mins * 60, _stop)
    t.daemon = True
    orch._sleep_timer = t
    t.start()
    orch.speak(f"Sleep timer set for {mins} minutes.")
    return True


def handle_media(orch, c):
    if _has_word(c, ["app", "apps", "build", "task", "project", "code"]):
        return False
    if "sleep timer" in c or "sleep in" in c:
        return handle_sleep_timer(orch, c)

    # Persistence: If YouTube is active, prioritize it
    if orch.yt.is_session_active() or orch.ctx.active_engine == "youtube":
        if any(_wm(x, c) for x in ["stop", "pause", "halt", "resume", "play"]):
            orch.speak(orch.yt.control_player("pause" if any(_wm(x, c) for x in ["stop", "pause", "halt"]) else "play"))
        elif any(_wm(x, c) for x in ["next", "skip"]):
            orch.speak("Playing next on YouTube.")
            orch.speak(orch.yt.control_player("next"))
        elif _wm("previous", c) or _wm("back", c):
            orch.speak(orch.yt.control_player("backward"))
        else:
            orch.speak("YouTube is playing. Say pause, resume, next, or a volume level.")
        return True

    if any(_wm(x, c) for x in ["stop", "pause", "halt"]):
        orch.music.stop()
        orch.speak("Playback stopped.")
    elif _wm("next", c) or _wm("skip", c):
        orch.music.next()
    elif _wm("previous", c) or any(_wm(x, c) for x in ["play", "resume", "continue"]):
        # Nothing of Flexie's own is playing: use the Windows media key, which any player (Spotify, a browser tab) obeys.
        from engines.system import SystemCtrl
        SystemCtrl.media("previous" if _wm("previous", c) else "play")
        orch.speak("Sent the previous-track key to your media player." if _wm("previous", c) else "Sent play and pause to your media player.")
    return True
