# CPS-232-Final
 Zombie Simulator

This Python project simulates humans and zombies on a grid. Each round, humans move, zombies chase them, and the program handles infections, births, and zombie deaths. The final version starts with 200 humans and 25 zombies on a 25 by 10 grid.

## Files

| File | What it does |
| --- | --- |
| [Zombie Simulator.py](Zombie%20Simulator.py) | The original version with the game loop, worker processes, and SQLite saves. |
| [Zombie Simulator Midterm.py](Zombie%20Simulator%20Midterm.py) | A smaller version with a different birth rule and an option to save as JSON. |
| [Zombie Simulator Stage 2.py](Zombie%20Simulator%20Stage%202.py) | Moves the event logic into its own function and adds a speed comparison. |
| [Zombie Simulator Stage 3.py](Zombie%20Simulator%20Stage%203.py) | Runs the same code as the Stage 2 file. Its opening text is different. |
| [CPS_310_Test_2.py](CPS_310_Test_2.py) | Adds the ontology and tests that check the game’s rules. |
| [Zombie Simulator Final.py](Zombie%20Simulator%20Final.py) | The version to run. It prints the test results after the game ends. |

## Run the final version

Open a terminal in this folder and run the final script.

```sh
python "Zombie Simulator Final.py"
```

The ontology describes the game’s pieces and rules. The earlier birth code passed **7 of 15** checks. The revised code passed **all 15** because it also catches invalid inputs. The final program saves the ontology and test results in the `evidence` folder.

The `--demo` option runs the checks without showing the rounds.

```sh
python "Zombie Simulator Final.py" --demo
```
