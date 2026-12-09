# Why automated testing?

An automated test is a small piece of code that runs your real code and checks the result.
With a few in place, you can change your program and find out in seconds whether you broke
something, instead of hearing it from a user.

## The smallest useful test

```python
# Your real code
def add(a, b):
    return a + b

# Your test code
def test_add():
    result = add(2, 3)
    assert result == 5  # stop with an error if this is not true
```

The test calls `add` with known inputs and uses `assert` to state what the answer must be.
Run it with rustest, the test runner this guide uses:

{{< termshow file="intro-why-test-pass" autoplay="false" loop="false" >}}

rustest found the test, ran it, and reports `1 passed`. That run is now free to repeat after
every change.

## Why not check by hand?

Most bugs live in code you wrote last month, broken by a change you made today. Checking by
hand works for a small program, then stops keeping up: it takes longer each time, you skip
the tedious parts, and you forget the odd case that broke last spring. A test writes the
check down so the computer repeats it exactly.

## What tests give you

- **Freedom to change code.** A test pins down what the code does from the outside. Rewrite
  how it does it; while the test passes, the behavior is the same.
- **Bugs found before users find them**, including the case where code should fail:

```python
from rustest import raises

def test_divide_by_zero():
    with raises(ZeroDivisionError):
        result = 10 / 0
```

- **Examples that stay correct.** A comment about how to call a function can go stale
  unnoticed. A test that calls it fails the moment it stops working.
- **Specific feedback.** When something breaks, the report says what and where.

Here a login test expects `"Invalid password"` for `login("Alice", "wrong")`:

<!--rustest.mark.skip-->
```python
# auth.py
USERS = {"alice": "s3cret", "bob": "hunter2"}

def login(username, password):
    if username not in USERS:
        return "User not found"
    if USERS[username] != password:
        return "Invalid password"
    return "Welcome"

# test_login.py (one of its five tests)
def test_login_with_invalid_password():
    message = login("Alice", "wrong")
    assert message == "Invalid password"
```

{{< termshow file="intro-why-test-feedback" autoplay="false" loop="false" >}}

The report names the failing test, its file and line, and diffs expected (`-`) against
actual (`+`). The code said `User not found` because the lookup is case-sensitive. The
other four tests still ran, so `4 passed, 1 failed` tells you how much is broken.

## Test first, or after

**Test-driven development (TDD)** writes the test first: write a failing test, write the
code until it passes, then tidy up while rerunning it. It makes you decide what "working"
means before you start. Tests written after the code are just as good at catching the next
change that breaks it.

When someone reports a bug, write a test that reproduces it, then fix the code until it
passes. The test stays, so that bug cannot come back unnoticed.

## Common objections

| Objection | Answer |
|---|---|
| "Tests take too long to write" | You get faster, and they replace checking by hand and hunting bugs you introduced weeks ago. |
| "My code is simple" | Simple code still has bugs, and it grows. Testing a small program is easier than a large one. |
| "I'll write them later" | Later rarely comes. The code is freshest in your mind now. |

## Why rustest

rustest is a test runner for Python. It runs pytest suites unchanged and agrees with pytest on
node ids, outcomes and exit codes, only faster. Parallel workers (`-n`), async tests,
`mocker` and `--cov` are built in. The ideas in this guide (test functions, `assert`,
fixtures, parametrization, marks) are pytest's, so they carry over to most Python projects,
and tests written with `from rustest import ...` also run under pytest. Already have a pytest
suite? See [moving from pytest](pytest-compat.md).

Next: [write your first test](intro-first-test.md), or read
[testing basics](intro-testing-basics.md) first.
