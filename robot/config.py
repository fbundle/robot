"""config.py: every setting of the world, as a new run starts with them. The run log records the settings in force:
to change the rules of a run already going, add a settings line to the log ({"t": step, "config": {...}}).
"""
from pydantic import BaseModel, ConfigDict, Field


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    AGENTS: int = Field(3, description="agents in a new world (at most MAX_ALIVE)")
    W: int = Field(64, description="world width; the world wraps around (~2.5 days to walk across)")
    H: int = Field(64, description="world height")
    VIEW: int = Field(5, description="how many cells away an agent sees: 5 is an 11x11 square, described as a list")
    MAP: int = Field(0, description="the seed of the world: where trees grow and when, and, for any number but 0, the rivers, mountains and fish (0 = the plain meadow). The same seed, the same world")
    RIVER_COST: int | float = Field(2, description="energy for a step into a river cell (swimming)")
    FISH_CHANCE: float = Field(0.2, description="chance that fish() from a river cell, or next to one, catches a fish (1 food)")
    RIVER_FERTILE: float = Field(0.6, description="share of new trees that grow within 2 cells of a river")
    MOUNTAIN_COST: int | float = Field(3, description="energy for a step onto a mountain cell (climbing)")
    MOUNTAIN_VIEW: int = Field(10, description="how far an agent sees while standing on a mountain")
    WRAP: bool = Field(False, description="the world wraps around like a torus; false = it has edges you cannot cross")
    HEAR: int = Field(2, description="how many cells away speech carries: 2 is a 5x5 square")
    START_ENERGY: int | float = Field(40, description="energy at birth")
    MAX_ENERGY: int | float = Field(60, description="the most energy an agent can hold")
    MOVE_COST: int | float = Field(1, description="energy for a step spent moving")
    DIAGONAL_EXTRA: int | float = Field(0.5, description="extra energy for a diagonal step")
    STILL_COST: int | float = Field(0.5, description="energy for a step spent not moving (waiting, talking, eating, asleep)")
    FOOD_VALUE: int | float = Field(40, description="energy one food restores")
    FOOD_START: int = Field(15, description="food spots at the start")
    FOOD_SPAWN: int | float = Field(0.05, description="chance a new food spot appears each step")
    FOOD_MAX: int = Field(30, description="most food spots on the ground at once")
    FOOD_PILE: tuple[int, int] = Field((2, 4), description="food in each new spot, lowest and highest")
    CARRY_MAX: int = Field(5, description="food an agent can carry")
    FOOD_SPOIL: int = Field(50, description="steps until carried food rots (food on the ground stays fresh)")
    CONTEXT_BUDGET: int = Field(20000, description="tokens of mind per day; its thinking stays in mind for the rest of the day")
    HUNGRY_AT: tuple[float, float] = Field((20, 10), description="energy at or below which the two hunger notices come (energy itself is never shown)")
    TIRED_AT: tuple[float, float] = Field((0.7, 0.85), description="fractions of the day's mind used when the two tired notices come")
    SLEEP_TICKS: int = Field(10, description="steps a night lasts")
    MEMORY_WORDS: int = Field(300, description="longest nightly memory, in words")
    DIARY_PAGES: int = Field(30, description="diary pages")
    DIARY_CHARS: int = Field(500, description="characters per diary page")
    HEIR_DELAY: tuple[int, int] | None = Field((10, 20), description="steps after a death before a newcomer wakes with the diary; null = never")
    MAX_ALIVE: int = Field(3, description="most agents alive at once; a newcomer waits for room")
    INNER_CALLS: int = Field(6, description="most model calls in one step (the diary is free, acting ends the step)")
    SHOW_RULES: bool = Field(False, description="tell the agents the rules (a read-only rules page and tool descriptions) or nothing")
    NAMES: list[str] = Field(["Ada", "Bo", "Cy", "Dee", "Eli", "Fay", "Gus", "Hal"], description="names for the first agents")
    MORE_NAMES: list[str] = Field(["Ivy", "Jo", "Kai", "Lu", "Mo", "Ned", "Ola", "Pim", "Quin", "Rue", "Sol", "Tam", "Uma",
                                    "Vic", "Wren", "Xan", "Yul", "Zed"], description="names for newcomers; after these, names get numbers")
