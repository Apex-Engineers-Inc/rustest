# Making tests reusable with fixtures

A fixture is a function that prepares something a test needs (an object, a file, a
connection) and hands it to every test that asks for it. You write setup once, and can
attach cleanup that runs whether the test passed or failed.

## A fixture

Mark a function with `@fixture` and have each test ask for it by name:

```python
from rustest import fixture

class ShoppingCart:
    def __init__(self):
        self.lines = []

    def add_item(self, name, price):
        self.lines.append((name, price))

    def remove_item(self, name):
        self.lines = [line for line in self.lines if line[0] != name]

    @property
    def total(self):
        return sum(price for _, price in self.lines)

@fixture
def cart():
    return ShoppingCart()

def test_add_item(cart):
    cart.add_item("Apple", 1.50)
    assert cart.total == 1.50

def test_remove_item(cart):
    cart.add_item("Apple", 1.50)
    cart.remove_item("Apple")
    assert cart.total == 0.00
```

Without the fixture, each test would build its own `ShoppingCart()`. With it, when setup
grows to five lines or needs a database, there is one place to change.

## How it works

Before running `test_add_item(cart)`, rustest sees the parameter `cart`, finds the fixture
with that name, calls it, and passes in the result. The parameter name is the whole
connection, so it must match exactly.

The fixture runs again for every test, so each test gets its own empty cart and nothing
leaks between tests.

## Cleaning up with `yield`

To clean up after a test, `yield` the value instead of returning it. Code before `yield`
runs before the test; code after it runs after, even if the test failed:

```python
import os
from rustest import fixture

@fixture
def temp_file():
    with open("test.txt", "w") as f:
        f.write("test data")
    yield "test.txt"
    os.remove("test.txt")

def test_read_file(temp_file):
    with open(temp_file) as f:
        assert f.read() == "test data"
```

## Fixtures that use other fixtures

A fixture asks for another fixture the same way a test does:

```python
from types import SimpleNamespace
from rustest import fixture

class Database:
    def connect(self):
        self.connected = True

    def disconnect(self):
        self.connected = False

    def create_user(self, email):
        return SimpleNamespace(email=email)

    def create_post(self, author, title):
        return SimpleNamespace(author=author, title=title)

@fixture
def database():
    db = Database()
    db.connect()
    yield db
    db.disconnect()

@fixture
def user(database):
    return database.create_user("alice@example.com")

def test_user_posts(database, user):
    post = database.create_post(user, "Hello World")
    assert post.author == user
```

rustest runs `database` first because `user` needs it. Within one test each fixture runs
once, so the test and `user` receive the same `database`.

## Built-in fixtures

These are available without defining them:

```python
import os

def test_create_file(tmp_path):
    file = tmp_path / "test.txt"
    file.write_text("hello world")
    assert file.read_text() == "hello world"

def test_with_env_var(monkeypatch):
    monkeypatch.setenv("API_KEY", "test_key_123")
    assert os.getenv("API_KEY") == "test_key_123"

def test_print_message(capsys):
    print("Hello, World!")
    assert capsys.readouterr().out == "Hello, World!\n"
```

| Fixture | Gives you |
|---|---|
| `tmp_path` | A `pathlib.Path` to an empty directory for this test. As in pytest, directories from the three most recent runs are kept for inspection; older ones are removed. |
| `monkeypatch` | Set environment variables, attributes and dict entries for one test; every change is undone afterwards. |
| `capsys` | `readouterr()` returns what the test printed, in `.out` and `.err`. |

There are more, including `tmp_path_factory`, `tmpdir`, `capfd`, `caplog`, `cache`,
`mocker` (built in, no pytest-mock needed), `pytestconfig` and `recwarn`. The
[fixtures guide](fixtures.md) covers them.

## A fake in place of a real service

A fixture can use `monkeypatch` to swap in a fake that records what your code asked for:

```python
from types import SimpleNamespace
from rustest import fixture

emails = SimpleNamespace(send=lambda to, subject, body: None)

def signup(email, password):
    emails.send(to=email, subject="Welcome!", body="Thanks for signing up")

@fixture
def sent_emails(monkeypatch):
    sent = []
    monkeypatch.setattr(emails, "send", lambda to, subject, body: sent.append(subject))
    return sent

def test_signup_sends_email(sent_emails):
    signup("alice@example.com", "password")
    assert sent_emails == ["Welcome!"]
```

After the test, `monkeypatch` puts the real `emails.send` back.

## When to use one

Use a fixture when several tests need the same setup, when something needs cleaning up, or
when setup is long enough to hide what the test checks. Leave setup in the test when only
one test uses it.

Next: [parametrization](intro-parametrization.md), or
[organizing your tests](intro-organizing.md). For scopes, `autouse` and `conftest.py`, see
the [fixtures guide](fixtures.md).
