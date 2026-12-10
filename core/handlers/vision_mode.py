def handle_vision_mode(orch, c):
    """"open/close vision mode": the 3D orb page was removed; say so and point at what still works."""
    orch.speak("Vision mode, the 3D orb page, has been removed. I can still look at your screen: "
               "say 'check my screen' or 'what's on my screen'.")
    return True
