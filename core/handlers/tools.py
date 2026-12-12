import ast
import logging
import operator
import re

from engines.system import SystemCtrl


def _safe_eval(node):
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        left, right = _safe_eval(node.left), _safe_eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or (abs(left) > 1 and abs(right) * len(str(int(abs(left)))) > 4000)):
            raise ValueError("number too large")
        return _BINOPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARYOPS:
        return _UNARYOPS[type(node.op)](_safe_eval(node.operand))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS
            and len(node.args) == 1 and not node.keywords):
        return _FUNCS[node.func.id](_safe_eval(node.args[0]))
    raise ValueError("unsupported expression")


class CalcError(ValueError):
    """A maths question with a plain-English reason it has no answer."""


def _sqrt(x):
    if x < 0:
        raise CalcError("The square root of a negative number has no real answer.")
    import math
    return math.sqrt(x)


def _fact(x):
    import math
    if x < 0 or x != int(x):
        raise CalcError("Factorial only works for whole numbers zero or more.")
    if x > 1000:
        raise CalcError("That factorial is too large to say.")
    return math.factorial(int(x))


_FUNCS = {"sqrt": _sqrt, "fact": _fact}


_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARYOPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


_NUM_WORD = (r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
             r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million)")


def _words_to_digits(text: str) -> str:
    """'two plus twenty five' -> '2 plus 25' (runs of number words, 'and' allowed inside a run)."""
    from utils.voice_parse import parse_number

    def repl(m):
        v = parse_number(m.group(0))
        return str(v) if v is not None else m.group(0)
    return re.sub(rf"\b{_NUM_WORD}(?:[\s-]+(?:and\s+)?{_NUM_WORD})*\b", repl, text)


def _extract_expr(c: str) -> str:
    text = _words_to_digits(c.lower())
    text = re.sub(r"(\d)\s*x\s*(\d)", r"\1*\2", text)                  # "2x3", "2 x 3"
    # functions and fractions (before the generic replacements eat "of")
    text = re.sub(r"\b(?:square\s+root|sqrt|root)\s+(?:of\s+)?(-?[\d.]+(?:e[+-]?\d+)?)", r" sqrt(\1) ", text)
    text = re.sub(r"\bfactorial\s+(?:of\s+)?([\d.]+)|([\d.]+)\s*(?:factorial|!)", lambda m: f" fact({m.group(1) or m.group(2)}) ", text)
    text = re.sub(r"\b(?:a\s+)?half\s+of\b", " 0.5* ", text)
    text = re.sub(r"\b(?:a|one)\s+third\s+of\b", " (1/3)* ", text)
    text = re.sub(r"\b(?:a|one)\s+quarter\s+of\b", " 0.25* ", text)
    text = re.sub(r"\b(?:double|twice)\s+(?:of\s+)?", " 2* ", text)
    text = re.sub(r"\b(?:triple|thrice)\s+", " 3* ", text)
    text = re.sub(r"\braised\s+to(?:\s+the\s+power(?:\s+of)?)?\b|\bto\s+the\s+power(?:\s+of)?\b|\^", " ** ", text)
    text = re.sub(r"\bnegative\s+(?=\d)", "-", text)                    # "negative 5 plus 3"
    text = re.sub(r"(^|[^\d\s]\s*|\b(?:is|of|calculate|compute|what's)\s+)minus\s+(?=\d)", r"\1-", text)  # leading "minus 5"
    replacements = [
        (r"\bto the power of\b", "**"),
        (r"\bpower of\b", "**"),
        (r"\bsquared\b", "**2"),
        (r"\bcubed\b", "**3"),
        (r"\bmultiplied by\b", "*"),
        (r"\bdivided by\b", "/"),
        (r"\bpercent of\b", "*0.01*"),
        (r"\bplus\b", "+"),
        (r"\bminus\b", "-"),
        (r"\btimes\b", "*"),
        (r"\binto\b", "*"),
        (r"\bover\b", "/"),
        (r"\bmodulo\b", "%"),
        (r"\bmod\b", "%"),
        (r"\bx\b", "*"),
    ]
    for pattern, repl in replacements:
        text = re.sub(pattern, repl, text)
    return "".join(re.findall(r"sqrt|fact|\d+\.?\d*(?:e[+-]?\d+)?|\.\d+|\*\*|[+\-*/%()]", text))


def handle_calc(orch, c):
    expr = _extract_expr(c)
    if not expr:
        orch.speak("I couldn't find any numbers to calculate.")
        return True
    try:
        tree = ast.parse(expr, mode="eval")
        result = _safe_eval(tree)
        said = _say_number(result)
        orch.speak(f"That equals {said}.")
        orch.ctx.update(last_response=str(result))
    except CalcError as e:
        orch.speak(str(e))
    except ZeroDivisionError:
        orch.speak("You can't divide by zero.")
    except Exception as _e:
        logging.debug("[core/handlers/tools.py:67] Swallowed exception: %s: %s", type(_e).__name__, _e)
        msg = str(_e)
        orch.speak("That number is too large to work out." if "too large" in msg or isinstance(_e, OverflowError)
                   else "I couldn't calculate that. Please try a simpler math question.")
    return True


def _say_number(result) -> str:
    """A result that reads well aloud: 0.3 not 0.30000000000000004, no 400-digit numbers."""
    import math
    if isinstance(result, float):
        if math.isinf(result) or math.isnan(result):
            raise CalcError("That number is too large to work out.")
        if result.is_integer() and abs(result) < 1e15:
            result = int(result)
        else:
            return f"{result:.10g}".replace("e+", " times ten to the ").replace("e-", " times ten to the minus ")
    if isinstance(result, int) and abs(result) >= 10 ** 15:
        digits = len(str(abs(result)))
        lead = f"{result / 10 ** (digits - 1):.3g}"
        return f"about {lead} times ten to the {digits - 1} (a {digits}-digit number)"
    return str(result)


def handle_status(orch, c):
    low = (c or "").lower()
    try:
        if re.search(r"wi-?fi|internet|network|\bonline\b|\bconnected\b", low):
            orch.speak(SystemCtrl.wifi_status())                      # the question was about the connection, not the CPU
            return True
        if "battery" in low and not re.search(r"\bcpu\b|\bram\b|\bmemory\b|system", low):
            batt = SystemCtrl.battery_status()
            try:
                import psutil
                info = psutil.sensors_battery()
                state = "" if info is None else (", and it is charging." if info.power_plugged else ", running on battery.")
            except Exception:
                state = "."
            orch.speak(f"Battery is at {batt}{state or '.'}")
            return True
        cpu, ram = SystemCtrl.cpu_ram()
        batt = SystemCtrl.battery_status()
        orch.speak(f"CPU is at {cpu} percent, RAM at {ram} percent, battery at {batt}.")
    except Exception as _e:
        logging.debug("[core/handlers/tools.py:77] Swallowed exception: %s: %s", type(_e).__name__, _e)
        orch.speak("I couldn't read the system status right now.")
    return True


def handle_memory(orch, c):
    """Delegate to unified memory handler."""
    from core.handlers.memory_system import handle_memory_system
    return handle_memory_system(orch, c)


def handle_translate(orch, c):
    m = re.search(r"^translate\s+(.+?)\s+to\s+([a-zA-Z][a-zA-Z \-]*)$", c.strip(), re.IGNORECASE)
    if not m:
        orch.speak("Say something like 'translate hello to Spanish'.")
        return True
    text, lang = m.group(1).strip(), m.group(2).strip()
    orch.speak(f"Translating to {lang}.")
    try:
        result = orch.brain.translate(text, lang)
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("translate failed: %s: %s", type(e).__name__, e)
        result = None
    if not result or not str(result).strip():
        orch.speak("I couldn't translate that right now. The language model didn't answer, so please try again in a moment.")
        return True
    orch.ctx.update(last_response=result)
    orch.speak(result)
    return True
