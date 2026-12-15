"""Read-only built-ins plus operator-owned JSON recipes."""
import json
from importlib.resources import files
from pathlib import Path
from .models import Recipe


def built_in_recipes(*, live_only=False) -> dict[str, Recipe]:
    root = files("membrane_control").joinpath("resources")
    names = ["presets.json"] if live_only else ["simulation.json", "presets.json"]
    result = {}
    for name in names:
        for item in json.loads(root.joinpath(name).read_text(encoding="utf-8")):
            recipe = Recipe.from_dict(item)
            if live_only and recipe.simulation_only:
                raise ValueError("Only hardware sequences can be bundled in the live application")
            result[recipe.name] = recipe
    return result


def lab_preset_dirs(home: Path, executable: Path) -> tuple[Path, ...]:
    """Read older launcher folders in place. New saves stay in the configured folder."""
    project = home / "Documents" / "ChatGPT" / "water-ba"
    return (project / "membrane-control-0130" / "presets",
            project / "basu-membrane-control" / "presets",
            executable.parent / "presets")


def read_recipes(path) -> list[Recipe]:
    """Read one saved program, a run export, or a presets.json collection."""
    with Path(path).open("rb") as handle:
        raw = handle.read(65537)
    if len(raw) > 65536:
        raise ValueError("Recipe file is too large")
    try:
        # json.loads detects UTF-8, BOMs and Windows UTF-16 when given bytes.
        data = json.loads(raw)
    except RecursionError as exc:
        raise ValueError("Recipe JSON is nested too deeply") from exc
    if isinstance(data, dict) and "schema_version" not in data and "recipe" in data and "run_id" in data:
        data = data["recipe"]  # Never import device or calibration settings from a run.
    if isinstance(data, list):
        if not data:
            raise ValueError("No recipes found in this file")
        return [Recipe.from_dict(item) for item in data]
    return [Recipe.from_dict(data)]


def read_recipe(path) -> Recipe:
    recipes = read_recipes(path)
    if len(recipes) != 1:
        raise ValueError("Expected a single sequence")
    return recipes[0]


def write_recipe(path, recipe: Recipe):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(recipe.to_dict(), indent=2, allow_nan=False, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)
