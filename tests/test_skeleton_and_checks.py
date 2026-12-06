"""Tests for the skeleton on large repos (area files, entry-point tags, route ordering) and for
decision_gate.py suggest-checks.

  python3 -m unittest -v tests/test_skeleton_and_checks.py
"""
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKELETON = os.path.join(KIT, "template", ".claude", "skills", "refresh-skeleton", "scripts", "skeleton.py")
GATE_DIR = os.path.join(KIT, "template", ".claude", "god", "decide")
sys.path.insert(0, GATE_DIR)
import decision_gate as gate  # noqa: E402


class Repo:
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="skel-")
        subprocess.run(["git", "init", "-q", "-b", "main", self.root], check=True)

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def read(self, rel):
        with open(os.path.join(self.root, rel)) as fh:
            return fh.read()

    def skeleton(self, *args):
        r = subprocess.run([sys.executable, SKELETON, self.root, *args], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return r.stdout

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


def php_class(name, extra="", methods=3):
    body = "".join("    public function method%d()\n    {\n    }\n" % i for i in range(methods))
    return "<?php\n\nnamespace App;\n\n%sclass %s\n{\n%s}\n" % (extra, name, body)


class TestEntryPoints(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.close()

    def test_folder_name_alone_is_not_an_entry_point(self):
        r = self.repo
        r.write("app/Actions/Notifications/MarkInboxReadAction.php", php_class("MarkInboxReadAction"))
        r.write("app/Notifications/InvoicePaid.php",
                "<?php\nnamespace App\\Notifications;\nuse Illuminate\\Notifications\\Notification;\n"
                "class InvoicePaid extends Notification\n{\n}\n")
        r.write("app/Actions/Webhooks/CreateWebhookSubscriptionAction.php", php_class("CreateWebhookSubscriptionAction"))
        r.write("app/Http/Controllers/Webhooks/StripeController.php", php_class("StripeController"))
        r.write("app/Http/Middleware/EnsureTeam.php",
                "<?php\nclass EnsureTeam\n{\n    public function handle($request, Closure $next)\n    {\n    }\n}\n")
        r.write("app/Console/Commands/Prune.php", "<?php\nclass Prune extends Command\n{\n}\n")
        r.skeleton()
        text = r.read(".ai/context/skeleton.md")
        self.assertIn("NOTIFICATION app/Notifications/InvoicePaid.php", text)
        self.assertNotIn("NOTIFICATION app/Actions/Notifications/MarkInboxReadAction.php", text)
        self.assertNotIn("WEBHOOK app/Actions/Webhooks/", text)
        self.assertIn("WEBHOOK app/Http/Controllers/Webhooks/StripeController.php", text)
        self.assertIn("MIDDLEWARE app/Http/Middleware/EnsureTeam.php", text)
        self.assertIn("COMMAND app/Console/Commands/Prune.php", text)

    def test_routes_come_first_and_are_not_crowded_out(self):
        r = self.repo
        for i in range(450):  # more than MAX_ENTRIES non-route entry points
            r.write("app/Console/Commands/C%03d.php" % i, "<?php\nclass C%03d extends Command\n{\n}\n" % i)
        r.write("routes/web.php", "<?php\n" + "".join(
            "Route::get('/page%d', [PageController::class, 'show']);\n" % i for i in range(300)))
        r.skeleton("--max-chars", "10000000")
        text = r.read(".ai/context/skeleton.md")
        entries = text.split("## Entry points", 1)[1].split("## Directory overview", 1)[0]
        lines = [ln for ln in entries.splitlines() if ln.startswith("- ")]
        self.assertTrue(lines[0].startswith("- ROUTE GET /page0"))
        self.assertEqual(sum(1 for ln in lines if ln.startswith("- ROUTE")), 300)
        self.assertIn("50 more entry points (50 COMMAND): the full list is in skeleton/entry-points.md", entries)
        full = r.read(".ai/context/skeleton/entry-points.md")
        self.assertEqual(sum(1 for ln in full.splitlines() if ln.startswith("- COMMAND")), 450)


class TestLargeRepo(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        r = self.repo
        for area, n in (("Actions/Billing", 45), ("Actions/Teams", 45), ("Actions/Tiny", 2), ("Models", 40),
                        ("Http/Controllers", 30), ("Enums", 30)):
            for i in range(n):
                name = "%s%d" % (area.split("/")[-1], i)
                r.write("app/%s/%s.php" % (area, name), php_class(name, methods=6))
        r.write("routes/web.php", "<?php\nRoute::get('/', [HomeController::class, 'index']);\n")

    def tearDown(self):
        self.repo.close()

    def test_nothing_is_dropped_when_the_map_is_too_big(self):
        r = self.repo
        out = r.skeleton("--max-chars", "12000")
        self.assertIn("area files", out)
        index = r.read(".ai/context/skeleton.md")
        self.assertIn("## Symbols by area", index)
        self.assertNotIn("top-level only", index)  # packed areas stay within the limit with members
        self.assertLessEqual(len(index), 12000)
        area_dir = os.path.join(r.root, ".ai", "context", "skeleton")
        files = sorted(f for f in os.listdir(area_dir) if f.endswith(".md"))
        allmaps = "".join(r.read(".ai/context/skeleton/" + f) for f in files)
        for cls in ("Models39", "Billing44", "Teams0", "Controllers29", "Enums12", "Tiny1"):
            self.assertIn("class %s " % cls, allmaps)
        self.assertIn("method5()", allmaps)  # members kept, not only top-level classes
        for f in files:
            self.assertLessEqual(len(r.read(".ai/context/skeleton/" + f)), 12000, f)
            self.assertIn("Generated at commit:", r.read(".ai/context/skeleton/" + f))

    def test_index_lists_key_areas_first_and_packs_small_folders(self):
        r = self.repo
        r.skeleton("--max-chars", "12000")
        index = r.read(".ai/context/skeleton.md").split("## Symbols by area", 1)[1]
        areas = [ln[2:].split(":")[0] for ln in index.splitlines() if ln.startswith("- ")]
        self.assertEqual(areas[0], "routes")
        self.assertTrue(areas[1].startswith("app/Models"), areas)
        self.assertLess(areas.index(next(a for a in areas if a.startswith("app/Http"))),
                        areas.index(next(a for a in areas if a.startswith("app/Enums"))))
        # Tiny (2 files) is packed with a neighbour instead of getting a file of its own
        self.assertFalse(any(a == "app/Actions/Tiny" for a in areas), areas)
        self.assertTrue(any("…" in a and a.startswith("app/Actions (") for a in areas), areas)

    def test_area_files_are_removed_when_the_map_fits_again(self):
        r = self.repo
        r.skeleton("--max-chars", "12000")
        self.assertTrue(os.path.isdir(os.path.join(r.root, ".ai", "context", "skeleton")))
        out = r.skeleton("--max-chars", "10000000")
        self.assertIn("mode: full", out)
        self.assertFalse(os.path.exists(os.path.join(r.root, ".ai", "context", "skeleton")))
        self.assertIn("class Models39 ", r.read(".ai/context/skeleton.md"))


class TestReviewRegressions(unittest.TestCase):
    """The four problems found in review of d683ba9."""

    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.close()

    def part_files(self, folder=".ai/context/skeleton"):
        d = os.path.join(self.repo.root, folder)
        return sorted(f for f in os.listdir(d) if f.endswith(".md")) if os.path.isdir(d) else []

    def big_repo(self, n=60):
        for area in ("Models", "Billing", "Teams"):
            for i in range(n):
                self.repo.write("app/%s/%s%d.php" % (area, area, i), php_class("%s%d" % (area, i), methods=6))

    def test_focused_map_never_deletes_other_files(self):
        r = self.repo
        self.big_repo()
        r.skeleton("--max-chars", "12000")
        main_parts = self.part_files()
        self.assertTrue(main_parts)
        r.write(".ai/context/skeleton/notes.md", "my handwritten notes\n")
        r.write(".ai/context/focused/notes.md", "more notes\n")
        r.skeleton("--max-chars", "12000", "--include", "app", "--out",
                   os.path.join(r.root, ".ai", "context", "focused.md"))
        self.assertEqual(r.read(".ai/context/skeleton/notes.md"), "my handwritten notes\n")
        self.assertEqual(r.read(".ai/context/focused/notes.md"), "more notes\n")
        self.assertEqual(self.part_files(), sorted(main_parts + ["notes.md"]))  # main index's areas intact
        focused = r.read(".ai/context/focused.md")
        self.assertIn("focused/", focused)
        self.assertNotIn("skeleton/", focused.split("## Symbols by area", 1)[-1])
        # regenerating the main map keeps the notes too, and never reuses their name
        r.skeleton("--max-chars", "12000")
        self.assertEqual(r.read(".ai/context/skeleton/notes.md"), "my handwritten notes\n")
        # once everything fits in one file, only the files this output wrote are removed
        r.skeleton("--max-chars", "10000000")
        self.assertEqual(self.part_files(), ["notes.md"])
        self.assertFalse(os.path.exists(os.path.join(r.root, ".ai", "context", "skeleton",
                                                     ".skeleton-files-skeleton.md.list")))

    def test_outputs_with_the_same_stem_keep_their_own_parts(self):
        r = self.repo
        self.big_repo()
        md = os.path.join(r.root, "map.md")
        txt = os.path.join(r.root, "map.txt")
        r.skeleton("--max-chars", "12000", "--out", md)
        links = re.findall(r"→ map/(\S+\.md)", r.read("map.md"))
        self.assertTrue(links)
        r.skeleton("--max-chars", "10000000", "--out", txt)   # small: fits in one file
        r.skeleton("--max-chars", "12000", "--out", txt)      # large: parts of its own
        for link in links:  # every part map.md links to is still there
            self.assertTrue(os.path.exists(os.path.join(r.root, "map", link)), link)
        self.assertIn("→ map.txt.parts/", r.read("map.txt"))
        r.skeleton("--max-chars", "10000000", "--out", txt)
        self.assertFalse(os.path.exists(os.path.join(r.root, "map.txt.parts")))
        for link in links:
            self.assertTrue(os.path.exists(os.path.join(r.root, "map", link)), link)

    def test_split_reaches_packages_below_a_shared_directory(self):
        r = self.repo
        for i in range(30):
            r.write(f"src/main/java/pkg{i}/Example{i}.java",
                    f"public class Example{i} {{\n"
                    f"    public void method{i}() {{}}\n"
                    "}\n")
        r.skeleton("--max-chars", "1300", "--engine", "regex")
        all_parts = "".join(r.read(".ai/context/skeleton/" + f) for f in self.part_files())
        for i in range(30):
            self.assertIn(f"method{i}()", all_parts)
        self.assertNotIn("top-level only", r.read(".ai/context/skeleton.md"))

    def test_preserves_preexisting_empty_part_directory(self):
        r = self.repo
        os.mkdir(os.path.join(r.root, "map"))
        out = os.path.join(r.root, "map.md")
        r.skeleton("--out", out)
        self.assertTrue(os.path.isdir(os.path.join(r.root, "map")))
        self.big_repo()
        r.skeleton("--out", out, "--max-chars", "12000")
        self.assertTrue(self.part_files("map"))
        r.skeleton("--out", out, "--max-chars", "10000000")
        self.assertEqual(os.listdir(os.path.join(r.root, "map")), [])

    def test_area_names_that_collide_get_distinct_files(self):
        r = self.repo
        for folder, cls in (("p/a-b", "One"), ("p-a/b", "Two"), ("p-a-b-2", "Three"), ("notes", "Four")):
            for i in range(25):
                r.write("%s/%s%d.php" % (folder, cls, i), php_class("%s%d" % (cls, i), methods=6))
        r.write(".ai/context/skeleton/notes.md", "keep\n")
        r.skeleton("--max-chars", "9000")
        index = r.read(".ai/context/skeleton.md")
        links = re.findall(r"→ skeleton/(\S+\.md)", index)
        self.assertEqual(len(links), len(set(l.lower() for l in links)), links)
        self.assertNotIn("notes.md", links)
        self.assertEqual(r.read(".ai/context/skeleton/notes.md"), "keep\n")
        everything = "".join(r.read(".ai/context/skeleton/" + l) for l in links)
        for cls in ("One24", "Two24", "Three24", "Four24"):
            self.assertIn("class %s " % cls, everything)

    def test_long_route_list_never_hides_the_area_index(self):
        r = self.repo
        self.big_repo(80)
        r.write("routes/web.php", "<?php\n" + "".join(
            "Route::get('/a/very/long/route/path/number/%d', [SomeLongControllerName::class, 'show'])"
            "->name('route.%d');\n" % (i, i) for i in range(1000)))
        r.skeleton()  # default 60,000 characters
        index = r.read(".ai/context/skeleton.md")
        self.assertLessEqual(len(index), 60000)
        self.assertIn("## Symbols by area", index)
        for f in self.part_files():
            if f != "entry-points.md":
                self.assertIn("skeleton/" + f, index)
        self.assertIn("the full list is in skeleton/entry-points.md", index)
        full = r.read(".ai/context/skeleton/entry-points.md")
        self.assertEqual(sum(1 for ln in full.splitlines() if ln.startswith("- ROUTE")), 1000)


class TestSuggestChecks(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.close()

    def found(self):
        return [c for c, _ in gate.detect_checks(self.repo.root)]

    def test_laravel_sail_aggregate_script_covers_npm(self):
        r = self.repo
        r.write("composer.json", json.dumps({
            "require-dev": {"laravel/sail": "^1", "pestphp/pest": "^3"},
            "scripts": {"ci:check": ["npm run lint:check", "@test"], "test": ["@php artisan test"]}}))
        r.write("compose.yaml", "services: {}\n")
        r.write("artisan", "")
        r.write("package.json", json.dumps({"scripts": {"lint:check": "eslint .", "test": "vitest"}}))
        # composer runs the JS lint but not the JS tests, so those are still suggested
        self.assertEqual(self.found(), ["vendor/bin/sail composer ci:check", "npm run test"])

    def test_composer_test_plus_js_scripts(self):
        r = self.repo
        r.write("composer.json", json.dumps({"scripts": {"test": "phpunit"}}))
        r.write("package.json", json.dumps({"scripts": {"lint": "eslint .", "typecheck": "tsc --noEmit",
                                                        "test": "vitest run"}}))
        r.write("pnpm-lock.yaml", "")
        self.assertEqual(self.found(), ["composer test", "pnpm run lint", "pnpm run typecheck", "pnpm run test"])

    def test_laravel_without_scripts_and_placeholder_npm_test(self):
        r = self.repo
        r.write("composer.json", json.dumps({"require-dev": {"phpunit/phpunit": "^11"}}))
        r.write("artisan", "")
        r.write("package.json", json.dumps({"scripts": {"test": "echo \"Error: no test specified\" && exit 1"}}))
        self.assertEqual(self.found(), ["php artisan test"])

    def test_js_aggregate_and_yarn(self):
        r = self.repo
        r.write("package.json", json.dumps({"scripts": {"ci": "turbo run lint test", "test": "jest"}}))
        r.write("yarn.lock", "")
        self.assertEqual(self.found(), ["yarn ci"])

    def test_other_ecosystems(self):
        r = self.repo
        r.write("Makefile", "VAR := 1\nbuild:\n\tgo build\ncheck: build\n\tgo vet\n")
        r.write("go.mod", "module x\n")
        self.assertEqual(self.found(), ["make check"])
        os.remove(os.path.join(r.root, "Makefile"))
        self.assertEqual(self.found(), ["go test ./..."])
        os.remove(os.path.join(r.root, "go.mod"))
        r.write("pyproject.toml", "[tool.pytest.ini_options]\n")
        self.assertEqual(self.found(), ["python3 -m pytest -q -x"])
        os.remove(os.path.join(r.root, "pyproject.toml"))
        r.write("tests/test_x.py", "")
        self.assertEqual(self.found(), ["python3 -m unittest discover -s tests"])

    def test_unittest_requires_a_discoverable_python_module(self):
        self.repo.write("tests/test_api.sh", "#!/bin/sh\nexit 1\n")
        self.repo.write("tests/test-sample.py", "raise AssertionError")
        self.repo.write("tests/unit/test_example.py", "import unittest")
        self.assertEqual(self.found(), [])
        self.repo.write("tests/unit/__init__.py", "")
        self.assertEqual(self.found(), ["python3 -m unittest discover -s tests"])

    def test_composer_running_only_lint_keeps_js_tests(self):
        r = self.repo
        r.write("composer.json", json.dumps({"scripts": {"ci:check": ["npm run lint", "phpunit"]}}))
        r.write("package.json", json.dumps({"scripts": {"lint": "eslint .", "typecheck": "vue-tsc --noEmit",
                                                        "test": "vitest run"}}))
        self.assertEqual(self.found(), ["composer ci:check", "npm run typecheck", "npm run test"])

    def test_composer_references_and_callbacks_are_followed(self):
        r = self.repo
        r.write("composer.json", json.dumps({"scripts": {
            "ci:check": ["Composer\\Config::disableProcessTimeout", "@js", "@php artisan test"],
            "js": ["pnpm lint", "npx vitest run"]}}))
        r.write("package.json", json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run",
                                                        "typecheck": "tsc"}}))
        r.write("pnpm-lock.yaml", "")
        # lint is run by name, test by running its own command; only the type check is left
        self.assertEqual(self.found(), ["composer ci:check", "pnpm run typecheck"])

    def test_printed_or_quoted_commands_do_not_count_as_runs(self):
        r = self.repo
        r.write("composer.json", json.dumps({"scripts": {"ci:check": [
            "echo npm test", "echo 'npm run lint'", "phpunit"]}}))
        r.write("package.json", json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run"}}))
        self.assertEqual(self.found(), ["composer ci:check", "npm run lint", "npm run test"])
        # real invocations, including after && and an env prefix, still count
        r.write("composer.json", json.dumps({"scripts": {"ci:check": [
            "phpunit && CI=1 npm run lint", "cross-env NODE_ENV=test npx vitest run --coverage"]}}))
        self.assertEqual(self.found(), ["composer ci:check"])

    def test_nothing_found(self):
        self.repo.write("README.md", "hi\n")
        self.assertEqual(self.found(), [])

    def test_write_only_fills_empty_checks(self):
        r = self.repo
        r.write(".ai/decision-gate.json", json.dumps({"_help": ["keep me"], "mode": "off", "checks": []}))
        r.write("package.json", json.dumps({"scripts": {"check": "npm run lint && npm test"}}))
        env = dict(os.environ, CLAUDE_PROJECT_DIR=r.root)
        cmd = [sys.executable, os.path.join(GATE_DIR, "decision_gate.py"), "suggest-checks", "--write"]
        res = subprocess.run(cmd, cwd=r.root, capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        cfg = json.loads(r.read(".ai/decision-gate.json"))
        self.assertEqual(cfg["checks"], ["npm run check"])
        self.assertEqual(cfg["_help"], ["keep me"])
        cfg["checks"] = ["make my-own-check"]
        r.write(".ai/decision-gate.json", json.dumps(cfg))
        res = subprocess.run(cmd, cwd=r.root, capture_output=True, text=True, env=env)
        self.assertIn("Not written", res.stdout)
        self.assertEqual(json.loads(r.read(".ai/decision-gate.json"))["checks"], ["make my-own-check"])


if __name__ == "__main__":
    unittest.main()
