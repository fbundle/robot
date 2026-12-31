"""config.py: every setting of the world, with its default.

game.py reads robot/config.json when it starts. Any setting left out of the file (or the whole file) keeps the default
below; a misspelled or wrongly typed setting is refused.
"""
import os

from pydantic import BaseModel, ConfigDict, Field, ValidationError

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    AGENTS: int = Field(3, description="agents in a new world (at most MAX_ALIVE)")
    W: int = Field(64, description="world width; the world wraps around (~2.5 days to walk across)")
    H: int = Field(64, description="world height")
    VIEW: int = Field(3, description="how many cells away an agent sees: 3 is a 7x7 square, described as a list")
    HEAR: int = Field(2, description="how many cells away speech carries: 2 is a 5x5 square")
    START_ENERGY: int | float = Field(40, description="energy at birth")
    MAX_ENERGY: int | float = Field(60, description="the most energy an agent can hold")
    MOVE_COST: int | float = Field(1, description="energy for a step spent moving")
    DIAGONAL_EXTRA: int | float = Field(0.5, description="extra energy for a diagonal step")
    STILL_COST: int | float = Field(0.5, description="energy for a step spent not moving (waiting, talking, eating, asleep)")
    FOOD_VALUE: int | float = Field(40, description="energy one food restores")
    FOOD_START: int = Field(40, description="food spots at the start")
    FOOD_SPAWN: int | float = Field(0.08, description="chance a new food spot appears each step")
    FOOD_MAX: int = Field(80, description="most food spots on the ground at once")
    FOOD_PILE: tuple[int, int] = Field((2, 4), description="food in each new spot, lowest and highest")
    CARRY_MAX: int = Field(5, description="food an agent can carry")
    FOOD_SPOIL: int = Field(50, description="steps until carried food rots (food on the ground stays fresh)")
    CONTEXT_BUDGET: int = Field(20000, description="tokens of mind per day; its thinking stays in mind for the rest of the day")
    TIRED_AT: tuple[float, float] = Field((0.7, 0.85), description="fractions of the day's mind used when the two tired notices come")
    SLEEP_TICKS: int = Field(10, description="steps a night lasts")
    MEMORY_WORDS: int = Field(300, description="longest nightly memory, in words")
    NOTE_KEYS: int = Field(30, description="notebook pages")
    NOTE_CHARS: int = Field(500, description="characters per notebook page")
    HEIR_DELAY: tuple[int, int] | None = Field((10, 20), description="steps after a death before a newcomer wakes with the notebook; null = never")
    MAX_ALIVE: int = Field(3, description="most agents alive at once; a newcomer waits for room")
    INNER_CALLS: int = Field(6, description="most model calls in one step (notebook and code are free, acting ends the step)")
    JS_TIMEOUT: int | float = Field(5, description="seconds a run_js call may take")
    JS_OUTPUT: int = Field(2000, description="characters of run_js output an agent gets back")
    SHOW_RULES: bool = Field(False, description="tell the agents the rules (a read-only rules page and tool descriptions) or nothing")
    NAMES: list[str] = Field(["Ada", "Bo", "Cy", "Dee", "Eli", "Fay", "Gus", "Hal"], description="names for the first agents")
    MORE_NAMES: list[str] = Field(["Ivy", "Jo", "Kai", "Lu", "Mo", "Ned", "Ola", "Pim", "Quin", "Rue", "Sol", "Tam", "Uma",
                                    "Vic", "Wren", "Xan", "Yul", "Zed"], description="names for newcomers; after these, names get numbers")


def load_config(path=CONFIG_FILE):
    if not os.path.exists(path):
        return Config()
    with open(path) as f:
        text = f.read()
    try:
        return Config.model_validate_json(text)
    except ValidationError as e:
        problems = "\n".join(f"  {'.'.join(map(str, err['loc'])) or '(file)'}: {err['msg']}" for err in e.errors())
        raise SystemExit(f"{path} has a problem:\n{problems}\nSettings are listed in config.py.")


def write_defaults(path=CONFIG_FILE):
    """Write config.json with every default, as a starting point to edit."""
    with open(path, "w") as f:
        f.write(Config().model_dump_json(indent=2) + "\n")
