# Tests must not be able to reach a real CLI

**What happened.** `forge route` and `forge doctor` show how full each provider's usage windows are. For agy that means running `agy -p /usage` (the same call `swap.py status` made). Two test runs during the build (one of mine for `forge route`, one of a subagent's for `forge doctor`) reached the real `agy` on this Mac that way, because nothing in the test environment stood between the code and the tools on `PATH`. The call is a usage query, not a coding session, and the tests ran with a temporary `HOME`, but it broke the rule "tests never call a real model CLI", and it made one test take 40 seconds.

**What forge does now.** An autouse fixture in `tests/conftest.py` puts a directory at the front of `PATH` with stand-ins for `claude`, `codex`, `agy`, `fw`, `gh`, `herdr-app`, `hc`, `launchctl` and `ollama` that print "tests must not run the real <tool>" and exit 97. A test that needs one of them puts its fake in front of that (`fake_bin`). So a test can no longer reach a real one by accident, whatever is installed.

**The lesson.** "The tests use fakes" is not enough when the code under test can shell out to anything on `PATH`. Block the real tools for the whole suite, and let each test opt in to a fake.

(Outside the tests: while checking `forge route` by hand on a scratch project, I ran it once for real, which asked `agy -p /usage` and Codex's and Claude's local usage files. That is what the command is for; it is noted here so the build log is complete.)
