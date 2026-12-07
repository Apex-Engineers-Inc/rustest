# Why automated testing?

An automated test is a small piece of code that runs your real code and checks the result.
Once you have a few, you can change your program and find out within seconds whether you
broke something, instead of finding out from a user. If you have never written a test
before, start here: this page explains what tests buy you. The next page,
[your first test](intro-first-test.md), has you write one.

## Bugs come from change

Most bugs are not in code you are writing. They are in code you wrote last month, broken
by a change you made today. Some familiar ways it happens:

- You add a feature and break an existing one.
- You fix a bug in one place and create another somewhere else.
- You change a function and forget it is called from five places.
- You ship code that worked on your machine and fails in production.

This happens to experienced developers too. The question is how quickly you find out.

## Checking by hand does not keep up

Without tests, you check your work by hand: run the program, click through it or type some
commands, look at what comes out, and repeat after every change.

That works for a small program. It stops working as the program grows, for three reasons.
It takes longer every time, because there is more to check. You skip things, because
checking the same screen for the twentieth time is tedious. And you forget things: six
months from now you will not remember the odd case that broke last spring.

## Let the computer do the checking

An automated test writes the checking down as code, so the computer can repeat it exactly,
as often as you like. Here is the smallest useful example, a function and a test for it:

```python
# Your real code
def add(a, b):
    return a + b

# Your test code
def test_add():
    result = add(2, 3)
    assert result == 5  # stop with an error if this is not true
```

The test calls `add` with known inputs and uses `assert` to state what the answer must
be. Run it with rustest, the test runner this guide uses, and you get an answer back with
no clicking and nothing to remember:

{{< termshow file="intro-why-test-pass" autoplay="false" loop="false" >}}

rustest found the test, ran it, and reports `1 passed`. That run is now free to repeat
after every change you make.

## What tests give you

### Freedom to change code

A test pins down what your code is supposed to do. With one in place, you can rewrite how
the code does it and rerun the test to confirm nothing changed from the outside:

```python
from types import SimpleNamespace

def register_user(email, password):
    return SimpleNamespace(email=email, is_active=True)

def test_user_registration():
    user = register_user("alice@example.com", "password123")
    assert user.email == "alice@example.com"
    assert user.is_active is True
```

Rewrite `register_user` however you like. While this test passes, a new user still gets
the right email and is still active.

### Bugs found before your users find them

A test can check that your code fails the way it should. This one passes only if dividing
by zero raises `ZeroDivisionError`:

```python
from rustest import raises

def test_divide_by_zero():
    with raises(ZeroDivisionError):
        result = 10 / 0
```

If the error is not raised, the test fails, and you find out during development rather
than after you ship.

### Examples that stay correct

A test shows how your code is meant to be called:

```python
from types import SimpleNamespace

def send_email(to, subject, body):
    return SimpleNamespace(success=True)

def test_send_email():
    # This test shows how to use send_email()
    result = send_email(
        to="user@example.com",
        subject="Welcome!",
        body="Thanks for signing up"
    )
    assert result.success is True
```

A comment describing `send_email` can go out of date without anyone noticing. This example
cannot: if `send_email` changes and the example stops working, the test fails.

### Fast, specific feedback

When something does break, a test tells you what and where. Here is a login module with
five tests. Four pass. The fifth expects that logging in as `"Alice"` with the wrong
password says `"Invalid password"`:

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

Run the suite:

{{< termshow file="intro-why-test-feedback" autoplay="false" loop="false" >}}

The report names the failing test and its file and line, and shows the line that failed
with an arrow on it. Under `AssertionError` is a diff: `-` is what the test expected and
`+` is what the code returned. The code said `User not found`, because the usernames in
`USERS` are lowercase and the lookup is case-sensitive. Whether that is a bug in the code
or in the test is now a decision you make on purpose, not something a user reports.

The other four tests still ran. One failure does not stop the rest of the suite, so the
last line, `4 passed, 1 failed`, tells you how much is broken.

## How testing fits into your work

A common way to work, called **test-driven development (TDD)**, puts the test first:

1. Write a test that describes what you want the code to do.
2. Run it. It fails, because the code does not exist yet.
3. Write the code that makes it pass.
4. Run it again. It passes.
5. Tidy the code up, rerunning the test to make sure you did not break it.

Writing the test first makes you decide what "working" means before you start, and you
think about the awkward cases while they are cheap to handle. You do not have to work this
way. Tests written after the code are just as useful for catching the next change that
breaks it.

## A worked example: a shopping cart

Here is a small shopping cart and three tests for it. The `cart` fixture hands each test a
new, empty cart; [fixtures](intro-fixtures.md) get their own page later.

```python
from rustest import fixture

class ShoppingCart:
    def __init__(self):
        self.lines = []
        self.discount = 0.0

    def add_item(self, name, price, quantity=1):
        self.lines.append((name, price, quantity))

    def remove_item(self, name):
        self.lines = [line for line in self.lines if line[0] != name]

    def apply_discount(self, fraction):
        self.discount = fraction

    @property
    def total(self):
        subtotal = sum(price * quantity for _, price, quantity in self.lines)
        return subtotal * (1 - self.discount)

@fixture
def cart():
    return ShoppingCart()

def test_add_item_to_cart(cart):
    cart.add_item("Apple", price=1.50, quantity=3)
    assert cart.total == 4.50

def test_remove_item_from_cart(cart):
    cart.add_item("Apple", price=1.50, quantity=3)
    cart.remove_item("Apple")
    assert cart.total == 0.00

def test_cart_applies_discount(cart):
    cart.add_item("Laptop", price=1000.00)
    cart.apply_discount(0.10)  # 10% off
    assert cart.total == 900.00
```

With these in place:

- When you change how discounts are calculated, the tests tell you whether totals moved.
- When you add a feature, such as gift cards, you can write its tests first.
- When someone reports a bug, you write a test that reproduces it, then fix the code until
  the test passes. The test stays, so that bug cannot come back unnoticed.

## Common objections

### "Writing tests takes too long"

At first it does, and you get faster. Weigh it against the time it replaces: checking by
hand after every change, tracking down a bug you introduced two weeks ago, and fixing one
in production.

### "My code is simple, I don't need tests"

Simple code still has bugs, and simple code grows. Adding tests to a small program is
easier than adding them to a large one.

### "I'll write tests later"

Later rarely comes. The best time to write a test is while the code is fresh in your mind.

## Why rustest

rustest runs test suites written for pytest, the most widely used Python test runner,
without changes, and agrees with pytest on which tests pass and which fail. The ideas in
this guide (test functions, `assert`, fixtures, parametrization, marks) are pytest's ideas,
so what you learn here carries over to most Python projects you will join. The examples
import from `rustest`; `import pytest` and `@pytest.fixture` work in rustest too.

## What's next?

Write and run a test of your own:

[Write your first test](intro-first-test.md)

Or read the fundamentals first:

[Testing basics](intro-testing-basics.md)
