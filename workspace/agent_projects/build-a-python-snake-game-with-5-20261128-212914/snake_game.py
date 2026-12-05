import random
import sys
import pygame

CELL = 20
COLS = 30
ROWS = 24
HUD = 40
WIDTH = COLS * CELL
HEIGHT = ROWS * CELL + HUD
FPS_BASE = 8

WHITE = (240, 240, 240)
BLACK = (20, 20, 20)
GREEN = (60, 200, 80)
DARK_GREEN = (30, 140, 50)
RED = (220, 60, 60)
YELLOW = (240, 200, 60)
GRAY = (60, 60, 60)
BLUE = (70, 130, 220)

LEVELS = [
    {"name": "Level 1", "food_to_win": 5, "speed": 0, "obstacles": 0, "wrap": True},
    {"name": "Level 2", "food_to_win": 7, "speed": 1, "obstacles": 4, "wrap": True},
    {"name": "Level 3", "food_to_win": 9, "speed": 2, "obstacles": 8, "wrap": False},
    {"name": "Level 4", "food_to_win": 11, "speed": 3, "obstacles": 12, "wrap": False},
    {"name": "Level 5", "food_to_win": 13, "speed": 4, "obstacles": 16, "wrap": False},
]


def make_obstacles(level_index, snake):
    cfg = LEVELS[level_index]
    spots = set()
    tries = 0
    while len(spots) < cfg["obstacles"] and tries < 500:
        tries += 1
        x = random.randrange(1, COLS - 1)
        y = random.randrange(1, ROWS - 1)
        pos = (x, y)
        if pos in snake or pos in spots:
            continue
        spots.add(pos)
    return spots


class Game:
    def __init__(self):
        pygame.init()
        pygame.display.set_caption("Snake - 5 Levels")
        self.screen = pygame.display.set_mode((WIDTH, HEIGHT))
        self.clock = pygame.time.Clock()
        self.font = pygame.font.SysFont("consolas", 18, bold=True)
        self.big_font = pygame.font.SysFont("consolas", 36, bold=True)
        self.reset_level(0, keep_score=False)

    def reset_level(self, level_index, keep_score=True):
        self.level_index = level_index
        self.cfg = LEVELS[level_index]
        mid = (COLS // 2, ROWS // 2)
        self.snake = [mid, (mid[0] - 1, mid[1]), (mid[0] - 2, mid[1])]
        self.direction = (1, 0)
        self.next_direction = (1, 0)
        self.food_eaten = 0
        self.score = 0 if not keep_score else getattr(self, "score", 0)
        self.obstacles = make_obstacles(level_index, self.snake)
        self.food = self.spawn_food()
        self.state = "playing"

    def spawn_food(self):
        while True:
            pos = (random.randrange(COLS), random.randrange(ROWS))
            if pos not in self.snake and pos not in self.obstacles:
                return pos

    @property
    def fps(self):
        return FPS_BASE + self.cfg["speed"] * 2

    def handle_events(self):
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pygame.quit()
                sys.exit()
            if event.type == pygame.KEYDOWN:
                key = event.key
                if key in (pygame.K_ESCAPE, pygame.K_q):
                    pygame.quit()
                    sys.exit()
                if self.state == "playing":
                    d = {
                        pygame.K_UP: (0, -1), pygame.K_w: (0, -1),
                        pygame.K_DOWN: (0, 1), pygame.K_s: (0, 1),
                        pygame.K_LEFT: (-1, 0), pygame.K_a: (-1, 0),
                        pygame.K_RIGHT: (1, 0), pygame.K_d: (1, 0),
                    }.get(key)
                    if d and (d[0] * -1, d[1] * -1) != self.direction:
                        self.next_direction = d
                elif self.state in ("dead", "level_complete"):
                    if key == pygame.K_RETURN or key == pygame.K_SPACE:
                        if self.state == "level_complete":
                            if self.level_index + 1 < len(LEVELS):
                                self.reset_level(self.level_index + 1, keep_score=True)
                            else:
                                self.state = "won"
                        else:
                            self.reset_level(self.level_index, keep_score=False)
                elif self.state == "won":
                    if key == pygame.K_RETURN or key == pygame.K_SPACE:
                        self.score = 0
                        self.reset_level(0, keep_score=False)

    def update(self):
        if self.state != "playing":
            return
        self.direction = self.next_direction
        hx, hy = self.snake[0]
        dx, dy = self.direction
        nx, ny = hx + dx, hy + dy

        if self.cfg["wrap"]:
            nx %= COLS
            ny %= ROWS
        elif not (0 <= nx < COLS and 0 <= ny < ROWS):
            self.state = "dead"
            return

        if (nx, ny) in self.snake or (nx, ny) in self.obstacles:
            self.state = "dead"
            return

        self.snake.insert(0, (nx, ny))
        if (nx, ny) == self.food:
            self.food_eaten += 1
            self.score += 10 * (self.level_index + 1)
            if self.food_eaten >= self.cfg["food_to_win"]:
                self.score += 50 * (self.level_index + 1)
                self.state = "level_complete"
            else:
                self.food = self.spawn_food()
        else:
            self.snake.pop()

    def draw(self):
        self.screen.fill(BLACK)
        for x, y in self.obstacles:
            pygame.draw.rect(self.screen, GRAY,
                             (x * CELL, HUD + y * CELL, CELL, CELL))
        fx, fy = self.food
        pygame.draw.rect(self.screen, RED,
                         (fx * CELL + 2, HUD + fy * CELL + 2, CELL - 4, CELL - 4),
                         border_radius=5)
        for i, (x, y) in enumerate(self.snake):
            color = DARK_GREEN if i else GREEN
            pygame.draw.rect(self.screen, color,
                             (x * CELL + 1, HUD + y * CELL + 1, CELL - 2, CELL - 2),
                             border_radius=4)
        head_x, head_y = self.snake[0]
        eye_cx = head_x * CELL + CELL // 2 + self.direction[0] * 4
        eye_cy = HUD + head_y * CELL + CELL // 2 + self.direction[1] * 4
        pygame.draw.circle(self.screen, WHITE, (eye_cx, eye_cy), 3)

        hud = (f"{self.cfg['name']}  Food {self.food_eaten}/{self.cfg['food_to_win']}"
               f"  Score {self.score}  Speed {self.fps}  [Esc/Q quit]")
        self.screen.blit(self.font.render(hud, True, WHITE), (8, 11))

        if self.state == "dead":
            self.overlay("GAME OVER", f"Score {self.score} - Enter to retry")
        elif self.state == "level_complete":
            self.overlay(f"{self.cfg['name']} CLEAR!", "Press Enter for next level")
        elif self.state == "won":
            self.overlay("YOU WIN!", f"Final score {self.score} - Enter to play again")

        pygame.display.flip()

    def overlay(self, title, subtitle):
        s = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        s.fill((0, 0, 0, 170))
        self.screen.blit(s, (0, 0))
        t = self.big_font.render(title, True, YELLOW)
        st = self.font.render(subtitle, True, WHITE)
        self.screen.blit(t, t.get_rect(center=(WIDTH // 2, HEIGHT // 2 - 16)))
        self.screen.blit(st, st.get_rect(center=(WIDTH // 2, HEIGHT // 2 + 24)))

    def run(self):
        while True:
            self.handle_events()
            self.update()
            self.draw()
            self.clock.tick(self.fps)


if __name__ == "__main__":
    Game().run()
