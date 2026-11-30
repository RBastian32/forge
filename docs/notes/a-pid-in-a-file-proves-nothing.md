# A pid in a file proves nothing

`forge stop --force` read the pid from `.forge/state/run.lock` and sent it SIGTERM. After a `forge run` had died or stopped, that number stayed in the file, and the operating system reuses pids: the reviewer's probe killed an unrelated `sleep` this way.

Fix: the pid is believed only while some process holds the `flock` on the file (which a dead process cannot), and a run that stops erases the pid.

Lesson: a lock answers "is it running"; a pid file only answers "what was its number once". Check the first before using the second.
