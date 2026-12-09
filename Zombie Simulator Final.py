"""
CPS310 Zombie Simulator - integrated edition

Group Members:
1. Sean Sanpietro
2. Ho'ah Bode
"""

import argparse
import json
from pathlib import Path
import sys
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from itertools import chain
from statistics import median
from tempfile import NamedTemporaryFile
import math
import os
import random
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor


WORKERS = min(4, max(2, os.cpu_count() or 2))
MAX_ROUNDS = 100


WIDTH, HEIGHT = 25, 10
STARTING_HUMANS, STARTING_ZOMBIES = 200, 25
HUMAN_REPRODUCTION_CHANCE = 0.025
ZOMBIE_DEATH_CHANCE = 0.08
ROUND_DELAY = 0.3


# The Test 2 ontology report documents the model and supplies validation messages.
ONTOLOGY = {
    "entities": ["Human", "Zombie", "Grid", "GameState", "BirthProposal"],
    "relationships": {
        "occupies": "Humans and zombies occupy grid cells.",
        "infects": "Zombies infect humans in the same cell.",
        "proposes": "Surviving humans near another human may propose births.",
        "accepts": "The merger accepts births into free cells.",
    },
    "rules": {
        "round": "Round numbers must be nonnegative integers.",
        "position": "Positions must be pairs of integer coordinates inside the grid.",
        "capacity": "Humans cannot exceed grid capacity.",
        "infection": "Each colliding human becomes one zombie.",
        "dimensions": "Grid dimensions must be positive integers.",
    },
}


def is_interactive():
    return "IPython" in sys.modules or hasattr(sys, "ps1")


def make_executor(mode="auto"):
    if mode == "serial":
        return nullcontext(None)
    if mode == "thread" or (mode == "auto" and is_interactive()):
        return ThreadPoolExecutor(max_workers=WORKERS)
    return ProcessPoolExecutor(max_workers=WORKERS)


def dispatch_jobs(executor, worker, jobs):
    dispatch = map if executor is None else executor.map
    return dispatch(worker, jobs)


def check_grid(width, height):
    if type(width) is not int or type(height) is not int:
        raise ValueError(ONTOLOGY["rules"]["dimensions"])

    if width <= 0 or height <= 0:
        raise ValueError(ONTOLOGY["rules"]["dimensions"])


def check_position(position, width, height):
    if not isinstance(position, (tuple, list)) or len(position) != 2:
        raise ValueError(ONTOLOGY["rules"]["position"])

    x, y = position

    if type(x) is not int or type(y) is not int:
        raise ValueError(ONTOLOGY["rules"]["position"])

    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(ONTOLOGY["rules"]["position"])


def resolve_births(survivors, zombies, proposed_births, width, height):
    check_grid(width, height)

    if len(survivors) > width * height:
        raise ValueError(ONTOLOGY["rules"]["capacity"])

    for position in chain(survivors, zombies, proposed_births):
        check_position(position, width, height)

    result = [tuple(position) for position in survivors]
    occupied = {tuple(position) for position in chain(survivors, zombies)}

    for proposal in proposed_births:
        if len(result) >= width * height:
            break

        baby = tuple(proposal)

        if baby not in occupied:
            result.append(baby)
            occupied.add(baby)

    return result


def validate_state(state, width, height):
    check_grid(width, height)

    if type(state.round_number) is not int or state.round_number < 0:
        raise ValueError(ONTOLOGY["rules"]["round"])

    if not isinstance(state.humans, (list, tuple)) or not isinstance(state.zombies, (list, tuple)):
        raise ValueError("Human and zombie populations must be sequences of positions.")
    if len(state.humans) > width * height:
        raise ValueError(ONTOLOGY["rules"]["capacity"])

    for position in chain(state.humans, state.zombies):
        check_position(position, width, height)


def validate_infections(humans, zombie_locations, survivors, infected):
    expected_survivors = Counter()
    expected_infected = Counter()
    for human in humans:
        expected = expected_infected if human in zombie_locations else expected_survivors
        expected[human] += 1

    if Counter(survivors) != expected_survivors or Counter(infected) != expected_infected:
        raise ValueError(ONTOLOGY["rules"]["infection"])


class GameState:
    def __init__(self, round_number, humans, zombies):
        self.round_number = round_number
        self.humans = humans
        self.zombies = zombies


class MemoryStorage:
    def __init__(self):
        self.state = None

    def load(self):
        return deepcopy(self.state)

    def save(self, state):
        self.state = deepcopy(state)


class FileStorage:
    # The Midterm JSON schema stores the same snapshot as SQLite.
    def __init__(self, file_name):
        self.file_name = Path(file_name)

    def load(self):
        try:
            with self.file_name.open(encoding="utf-8") as stream:
                data = json.load(stream)
        except FileNotFoundError:
            return None
        if not isinstance(data, dict) or not {"round_number", "humans", "zombies"} <= data.keys():
            raise ValueError("JSON save must contain round_number, humans, and zombies.")
        return GameState(data["round_number"], data["humans"], data["zombies"])

    def save(self, state):
        data = {
            "round_number": state.round_number,
            "humans": state.humans,
            "zombies": state.zombies,
        }
        temp_path = None
        try:
            with NamedTemporaryFile(
                dir=self.file_name.parent, encoding="utf-8", mode="w", delete=False
            ) as stream:
                temp_path = Path(stream.name)
                json.dump(data, stream)
            # Close the temporary file before replacing it on Windows.
            temp_path.replace(self.file_name)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


class DatabaseStorage:
    def __init__(self, file_name):
        self.connection = sqlite3.connect(file_name)
        try:
            self.connection.executescript(
                "CREATE TABLE IF NOT EXISTS runtime (round_number INTEGER);"
                "CREATE TABLE IF NOT EXISTS humans (x INTEGER, y INTEGER);"
                "CREATE TABLE IF NOT EXISTS zombies (x INTEGER, y INTEGER);"
            )
        except sqlite3.Error:
            self.connection.close()
            raise

    def load(self):
        # Read all three tables from one transaction, even if another run saves.
        with self.connection:
            self.connection.execute("BEGIN")
            round_data = self.connection.execute("SELECT round_number FROM runtime").fetchone()
            if round_data is None:
                return None
            humans = self.connection.execute("SELECT x, y FROM humans ORDER BY rowid").fetchall()
            zombies = self.connection.execute("SELECT x, y FROM zombies ORDER BY rowid").fetchall()
        return GameState(round_data[0], humans, zombies)

    def save(self, state):
        # Commit the complete replacement, or roll back if any insert fails.
        with self.connection:
            self.connection.execute("DELETE FROM runtime")
            self.connection.execute("DELETE FROM humans")
            self.connection.execute("DELETE FROM zombies")
            self.connection.execute("INSERT INTO runtime VALUES (?)", (state.round_number,))
            self.connection.executemany("INSERT INTO humans VALUES (?, ?)", state.humans)
            self.connection.executemany("INSERT INTO zombies VALUES (?, ?)", state.zombies)

    def close(self):
        self.connection.close()


def split_agents(agent_list):
    chunks = []
    chunk_size = max(1, math.ceil(len(agent_list) / WORKERS))

    for index in range(0, len(agent_list), chunk_size):
        chunks.append(agent_list[index:index + chunk_size])

    return chunks


def move_humans_worker(data):
    humans, seed, width, height = data
    generator = random.Random(seed)
    moved_humans = []

    for x, y in humans:
        direction = generator.randint(1, 4)

        if direction == 1:
            x += 1
        elif direction == 2:
            x -= 1
        elif direction == 3:
            y += 1
        else:
            y -= 1

        x = max(0, min(width - 1, x))
        y = max(0, min(height - 1, y))

        moved_humans.append((x, y))

    return moved_humans


def find_neighbors_worker(data):
    zombies, humans = data
    moved_zombies = []

    for zombie in zombies:
        closest_human = humans[0]
        closest_distance = math.dist(zombie, closest_human)

        for human in humans:
            distance = math.dist(zombie, human)

            if distance < closest_distance:
                closest_distance = distance
                closest_human = human

        x, y = zombie

        if x < closest_human[0]:
            x += 1
        elif x > closest_human[0]:
            x -= 1

        if y < closest_human[1]:
            y += 1
        elif y > closest_human[1]:
            y -= 1

        moved_zombies.append((x, y))

    return moved_zombies


def process_events_worker(data):
    humans, zombie_locations, human_locations, seed, width, height = data

    generator = random.Random(seed)
    survivors = []
    infected = []
    babies = []

    for x, y in humans:
        if (x, y) in zombie_locations:
            infected.append((x, y))
            continue

        survivors.append((x, y))
        nearby_human = False

        for x_change in [-1, 0, 1]:
            for y_change in [-1, 0, 1]:
                if x_change == 0 and y_change == 0:
                    continue

                if (x + x_change, y + y_change) in human_locations:
                    nearby_human = True

        if nearby_human and generator.random() < HUMAN_REPRODUCTION_CHANCE:
            baby_x = x + generator.choice([-1, 0, 1])
            baby_y = y + generator.choice([-1, 0, 1])

            baby_x = max(0, min(width - 1, baby_x))
            baby_y = max(0, min(height - 1, baby_y))

            babies.append((baby_x, baby_y))

    return survivors, infected, babies


def zombie_death_worker(data):
    zombies, seed = data
    generator = random.Random(seed)
    remaining_zombies = []

    for zombie in zombies:
        if generator.random() >= ZOMBIE_DEATH_CHANCE:
            remaining_zombies.append(zombie)

    return remaining_zombies


def process_events(humans, zombies, width, height, generator, executor=None):
    validate_state(GameState(0, humans, zombies), width, height)
    # JSON arrays are valid coordinates, but sets and Counter need tuples.
    humans = [tuple(position) for position in humans]
    zombies = [tuple(position) for position in zombies]
    zombie_locations = set(zombies)
    human_locations = set(humans)
    jobs = [
        (chunk, zombie_locations, human_locations, generator.randrange(2**64),
         width, height)
        for chunk in split_agents(humans)
    ]

    survivors = []
    infected = []
    proposed_births = []
    for living, new_zombies, babies in dispatch_jobs(executor, process_events_worker, jobs):
        survivors.extend(living)
        infected.extend(new_zombies)
        proposed_births.extend(babies)

    validate_infections(humans, zombie_locations, survivors, infected)
    survivors = resolve_births(survivors, zombies, proposed_births, width, height)

    death_jobs = [
        (chunk, generator.randrange(2**64))
        for chunk in split_agents(zombies + infected)
    ]
    remaining_zombies = []
    for group in dispatch_jobs(executor, zombie_death_worker, death_jobs):
        remaining_zombies.extend(group)

    validate_state(GameState(0, survivors, remaining_zombies), width, height)
    return survivors, remaining_zombies


def check_events(executor):
    humans = [(0, 0), (0, 0), (3, 3)]
    zombies = [(0, 0)]
    expected = ([(3, 3)], [(0, 0)] * 3)

    for pool in (None, executor):
        result = process_events(
            humans, zombies, 4, 4, random.Random(1), pool
        )
        if result != expected:
            raise AssertionError("Two humans on one zombie cell must both convert.")

        result = process_events(
            [], [], 4, 4, random.Random(1), pool
        )
        if result != ([], []):
            raise AssertionError("Empty populations should stay empty.")

    # These seeds make both humans propose the same birth cell.
    class BirthSeeds:
        def __init__(self):
            self.seeds = iter((206, 849))

        def randrange(self, stop):
            return next(self.seeds)

    for pool in (None, executor):
        result = process_events(
            [(0, 0), (1, 0)], [], 3, 3, BirthSeeds(), pool
        )
        if result != ([(0, 0), (1, 0), (0, 1)], []):
            raise AssertionError("Only one proposal can claim the same free cell.")


def demo_ontology():
    with make_executor() as executor:
        check_events(executor)

    for survivors, infected in (
        ([(0, 0)], []),
        ([], [(0, 0), (0, 0)]),
    ):
        try:
            validate_infections(
                [(0, 0)], {(0, 0)}, survivors, infected
            )
        except ValueError:
            pass
        else:
            raise AssertionError(
                "An incorrect infection result was accepted"
            )

    print("PASS - Event and infection checks passed.")


# Earlier birth handling, preserved for the required comparison.
def baseline_births(survivors, zombies, proposed_births, width, height):
    survivors = list(survivors)
    zombie_locations = set(zombies)
    occupied = set(survivors) | zombie_locations

    for baby in proposed_births:
        if len(survivors) >= width * height:
            break

        if baby not in occupied:
            survivors.append(baby)
            occupied.add(baby)

    return survivors


def check_case(function, case):
    name, humans, zombies, proposals, width, height, expected = case

    original = (
        list(humans),
        list(zombies),
        list(proposals),
    )

    try:
        actual = function(
            humans, zombies, proposals, width, height
        )
    except ValueError:
        actual = "rejected"
    except Exception as error:
        actual = type(error).__name__

    unchanged = (humans, zombies, proposals) == original

    return {
        "case": name,
        "expected": expected,
        "actual": actual,
        "inputs_unchanged": unchanged,
        "passed": actual == expected and unchanged,
    }


def run_pipeline_demo(evidence="evidence", *, final_state=None):
    evidence = Path(evidence)
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "ontology.json").write_text(
        json.dumps(ONTOLOGY, indent=2), encoding="utf-8"
    )

    cases = [
        ("empty", [], [], [], 3, 3, []),
        (
            "free birth",
            [(0, 0)], [], [(1, 1)], 3, 3,
            [(0, 0), (1, 1)],
        ),
        (
            "human cell occupied",
            [(0, 0)], [], [(0, 0)], 3, 3,
            [(0, 0)],
        ),
        (
            "zombie cell occupied",
            [], [(1, 1)], [(1, 1)], 3, 3,
            [],
        ),
        (
            "duplicate proposals",
            [], [], [(1, 1), (1, 1)], 3, 3,
            [(1, 1)],
        ),
        (
            "capacity and order",
            [(0, 0)], [], [(1, 0), (0, 0)], 2, 1,
            [(0, 0), (1, 0)],
        ),
        (
            "full grid",
            [(0, 0)], [], [(0, 0)], 1, 1,
            [(0, 0)],
        ),

        # Deliberately invalid inputs for the comparison.
        (
            "negative coordinate",
            [], [], [(-1, 0)], 3, 3, "rejected",
        ),
        (
            "outside grid",
            [], [], [(3, 0)], 3, 3, "rejected",
        ),
        (
            "fractional coordinate",
            [], [], [(0.5, 0)], 3, 3, "rejected",
        ),
        (
            "malformed coordinate",
            [], [], [(1,)], 3, 3, "rejected",
        ),
        (
            "invalid survivor",
            [(-1, 0)], [], [], 3, 3, "rejected",
        ),
        (
            "invalid zombie",
            [], [(3, 0)], [], 3, 3, "rejected",
        ),
        (
            "oversized population",
            [(0, 0), (0, 0)], [], [], 1, 1, "rejected",
        ),
        (
            "zero width",
            [], [], [], 0, 3, "rejected",
        ),
    ]

    results = {}
    lines = ["Zombie Simulator - ontology results", ""]

    for label, function in (
        ("Earlier AI baseline", baseline_births),
        ("Ontology-guided revision", resolve_births),
    ):
        rows = [check_case(function, case) for case in cases]
        results[label] = rows

        passed = sum(row["passed"] for row in rows)
        lines.append(
            f"{label}: {passed}/{len(rows)} checks passed"
        )

        for row in rows:
            status = "PASS" if row["passed"] else "FAIL"
            lines.append(
                f"  {status} - {row['case']}: {row['actual']}"
            )

        lines.append("")

    demo_ontology()

    if final_state is None:
        final_state = ZombieSimulation(
            MemoryStorage(), generator=random.Random(310)
        ).run(display=False)
        validation_label = "Event checks and full game"
    else:
        validation_label = "Event checks and final game state"
    validate_state(final_state, WIDTH, HEIGHT)
    lines.append(
        f"Final round {final_state.round_number}: "
        f"{len(final_state.humans)} humans, {len(final_state.zombies)} zombies"
    )
    lines.append(f"{validation_label}: PASS")

    approved = all(
        row["passed"]
        for row in results["Ontology-guided revision"]
    )

    lines.extend([
        "",
        f"Controlled revision gate: {'PASS' if approved else 'FAIL'}",
    ])

    (evidence / "comparison.json").write_text(
        json.dumps(results, indent=2) + "\n",
        encoding="utf-8",
    )

    (evidence / "results.txt").write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )

    print("\n".join(lines))
    print(f"Reports saved in {evidence.resolve()}")

    if not approved:
        raise SystemExit(1)


def benchmark_events():
    with make_executor() as executor:
        check_events(executor)
        print(f"Event checks passed. {type(executor).__name__}, {WORKERS} workers.")
        print("Median of 5 trials per mode (seconds). Speedup = serial / parallel.")
        print("Grid       Humans  Zombies     Serial   Parallel  Speedup")
        for side, human_count, zombie_count in (
            (25, 200, 50),
            (150, 10_000, 2_500),
            (400, 50_000, 12_500),
            (800, 200_000, 50_000),
        ):
            setup = random.Random(310)
            humans = [
                (cell % side, cell // side)
                for cell in setup.sample(range(side * side), human_count)
            ]
            zombies = [(setup.randrange(side), setup.randrange(side))
                       for _ in range(zombie_count)]
            timings = {None: [], executor: []}
            for trial in range(5):
                results = {}
                modes = (None, executor) if trial % 2 == 0 else (executor, None)
                for pool in modes:
                    generator = random.Random(trial)
                    start = time.perf_counter()
                    results[pool] = process_events(
                        humans, zombies, side, side, generator, pool
                    )
                    timings[pool].append(time.perf_counter() - start)
                if results[None] != results[executor]:
                    raise AssertionError(f"State mismatch at {side=}, {trial=}")
            serial = median(timings[None])
            parallel = median(timings[executor])
            print(f"{side:>3}x{side:<3} {human_count:>8,} {zombie_count:>8,}"
                  f" {serial:>10.6f} {parallel:>10.6f} {serial / parallel:>8.2f}x")


class ZombieSimulation:
    def __init__(self, storage, generator=None):
        self.storage = storage
        self.generator = random.Random() if generator is None else generator

    def create_state(self):
        cells = [(x, y) for x in range(WIDTH) for y in range(HEIGHT)]
        self.generator.shuffle(cells)
        humans = cells[:STARTING_HUMANS]
        zombies = [
            (self.generator.randrange(WIDTH), self.generator.randrange(HEIGHT))
            for _ in range(STARTING_ZOMBIES)
        ]
        return GameState(0, humans, zombies)

    def run(self, display=True, *, resume=True, executor_mode="auto", max_rounds=MAX_ROUNDS):
        state = self.storage.load() if resume else None
        if state is None:
            state = self.create_state()

        width, height = WIDTH, HEIGHT
        validate_state(state, width, height)
        if not state.humans or not state.zombies:
            print("The saved game has already ended.")
            return state

        with make_executor(executor_mode) as executor:
            while state.round_number < max_rounds:
                round_start = time.perf_counter()
                state.round_number += 1
                human_jobs = [
                    (chunk, self.generator.randrange(2**64), width, height)
                    for chunk in split_agents(state.humans)
                ]
                state.humans = list(chain.from_iterable(
                    dispatch_jobs(executor, move_humans_worker, human_jobs)
                ))

                neighbor_start = time.perf_counter()
                neighbor_jobs = [
                    (chunk, state.humans) for chunk in split_agents(state.zombies)
                ]
                state.zombies = list(chain.from_iterable(
                    dispatch_jobs(executor, find_neighbors_worker, neighbor_jobs)
                ))
                neighbor_time = time.perf_counter() - neighbor_start

                event_start = time.perf_counter()
                state.humans, state.zombies = process_events(
                    state.humans, state.zombies, width, height, self.generator,
                    executor,
                )
                validate_state(state, width, height)
                event_time = time.perf_counter() - event_start

                storage_start = time.perf_counter()
                self.storage.save(state)
                storage_time = time.perf_counter() - storage_start
                round_time = time.perf_counter() - round_start

                if display:
                    self.display_map(state)
                    print(
                        f"Round: {round_time:.3f}s | Neighbors: {neighbor_time:.3f}s | "
                        f"Events: {event_time:.3f}s | Storage: {storage_time:.3f}s"
                    )

                if not state.humans and not state.zombies:
                    print("Both populations are gone.")
                    return state
                if not state.humans:
                    print("The zombies win.")
                    return state
                if not state.zombies:
                    print("The humans survive.")
                    return state
                if display and state.round_number < max_rounds:
                    time.sleep(ROUND_DELAY)

        print(f"Stopped at round {state.round_number} (limit {max_rounds}).")
        return state

    def display_map(self, state):
        width, height = WIDTH, HEIGHT
        grid = [["."] * width for _ in range(height)]
        for x, y in state.humans:
            grid[y][x] = "H"
        for x, y in state.zombies:
            grid[y][x] = "Z"

        print("\nROUND", state.round_number)
        for row in grid:
            print("".join(row))
        print("Humans:", len(state.humans), "/", width * height)
        print("Zombies:", len(state.zombies))


def main(argv=None):
    parser = argparse.ArgumentParser(description="CPS310 Zombie Simulator")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="run ontology checks and write evidence")
    mode.add_argument("--benchmark", action="store_true", help="time the event phase in serial and parallel")
    parser.add_argument("--evidence-dir", default="evidence", help="where the ontology and test reports are saved")
    mode.add_argument("--ontology", action="store_true", help="print the embedded ontology report")
    parser.add_argument("--storage", choices=("sqlite", "json", "memory"), default="sqlite")
    parser.add_argument("--save-file", type=Path, help="SQLite or JSON save path")
    parser.add_argument("--resume", action="store_true", help="load an existing snapshot if present")
    parser.add_argument("--seed", type=int, help="reproduce random choices from a fresh start")
    parser.add_argument("--rounds", type=int, default=MAX_ROUNDS, help="maximum round number")
    parser.add_argument("--executor", choices=("auto", "serial", "process", "thread"), default="auto")
    parser.add_argument("--quiet", action="store_true", help="skip maps and round delays")
    args = parser.parse_args(argv)

    if args.ontology:
        print(json.dumps(ONTOLOGY, indent=2))
        return
    if args.demo:
        run_pipeline_demo(args.evidence_dir)
        return
    if args.benchmark:
        benchmark_events()
        return
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")
    if args.storage == "memory" and (args.save_file or args.resume):
        parser.error("Memory storage has no save file to load across launches.")

    storage = None
    try:
        if args.storage == "sqlite":
            storage = DatabaseStorage(args.save_file or "zombie_final.db")
        elif args.storage == "json":
            storage = FileStorage(args.save_file or "zombie_final.json")
        else:
            storage = MemoryStorage()

        print("CPS310 Zombie Simulator")
        print(f"{WIDTH} x {HEIGHT}, {STARTING_HUMANS} initial humans, "
              f"{STARTING_ZOMBIES} initial zombies")
        game = ZombieSimulation(storage, random.Random(args.seed))
        state = game.run(
            display=not args.quiet, resume=args.resume, executor_mode=args.executor,
            max_rounds=args.rounds,
        )
        run_pipeline_demo(args.evidence_dir, final_state=state)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"Zombie Simulator: {error}\n")
    finally:
        if isinstance(storage, DatabaseStorage):
            storage.close()


if __name__ == "__main__":
    main([] if is_interactive() else None)
