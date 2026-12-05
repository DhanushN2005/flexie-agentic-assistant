# Snake — 5 Levels (Python + Pygame)

A classic snake game with 5 levels of increasing difficulty: more food required, faster speed, more wall obstacles, and walls that stop wrapping on later levels.

## Requirements

- Python 3.8+
- pygame (`pip install pygame`)

## Run

```bash
python snake_game.py
```

## Controls

| Key | Action |
| --- | --- |
| Arrow keys / WASD | Steer |
| Enter / Space | Retry, next level, or restart |
| Esc / Q | Quit |

## Levels

| Level | Food to clear | Speed (FPS) | Obstacles | Edge walls |
| --- | --- | --- | --- | --- |
| 1 | 5 | 8 | 0 | wrap |
| 2 | 7 | 10 | 4 | wrap |
| 3 | 9 | 12 | 8 | solid |
| 4 | 11 | 14 | 12 | solid |
| 5 | 13 | 16 | 16 | solid |

Score carries across levels; bonus points are awarded for clearing each level.
