import csv
from oracle_generate import generate_r1_r2
from fuzzingbook.GrammarFuzzer import GrammarFuzzer, Grammar

# Define the grammar for Regular Path Expression
REGULAR_PATH_GRAMMAR = {
    "<start>": ["<expr>"],
    "<expr>": ["<expr>/<expr>", "<expr>*", "<expr>+", "<expr>{<n>}", "<expr>{<n>,<m>}", "<expr>{<n>,}", "<expr>{,<m>}", "<expr>?", "<expr>&<expr>", "<expr>|<expr>", "(<expr>)", "<atomic>"],
    "<atomic>": ["a", "b", "c", "1", "2", "x", "y", "foo", "bar", "test", "case", "python", "z3", "regex", "solver", "divide", "conquer"],
    "<n>": ["1", "2", "3", "4", "5"],
    "<m>": ["6", "7", "8", "9", "10"]
}

def test_generate_r1_r2():
    fuzzer = GrammarFuzzer(REGULAR_PATH_GRAMMAR)

    while True:
        test_cases = [
            {"L": fuzzer.fuzz(), "expected_x": None, "expected_y": None} for _ in range(10)
        ]

        results = []
        all_success = True

        for case in test_cases:
            L = case["L"]
            try:
                x, y = generate_r1_r2(L)
                results.append({"L": L, "x": x, "y": y, "status": "success"})
            except Exception as e:
                results.append({"L": L, "x": None, "y": None, "status": f"error: {str(e)}"})
                all_success = False

        with open("test_results.csv", "w", newline="") as csvfile:
            fieldnames = ["L", "x", "y", "status"]
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)

            writer.writeheader()
            writer.writerows(results)

        if all_success:
            break

if __name__ == "__main__":
    test_generate_r1_r2()