# Making tests reusable with fixtures

A fixture is a function that prepares something a test needs, such as an object, a file or
a connection, and hands it to every test that asks for it. With fixtures you write setup
code once instead of copying it into each test, and you can attach cleanup that runs after
the test whether it passed or failed.

## The problem: repeated setup

Here are three tests for a shopping cart:

```python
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

def test_add_item():
    cart = ShoppingCart()  # Same setup
    cart.add_item("Apple", 1.50)
    assert cart.total == 1.50

def test_remove_item():
    cart = ShoppingCart()  # Same setup again
    cart.add_item("Apple", 1.50)
    cart.remove_item("Apple")
    assert cart.total == 0.00

def test_multiple_items():
    cart = ShoppingCart()  # And again...
    cart.add_item("Apple", 1.50)
    cart.add_item("Banana", 0.75)
    assert cart.total == 2.25
```

Every test builds its own `ShoppingCart()`. That is one repeated line today. When creating
a cart grows to five lines, or needs a database, you have five lines in thirty tests to
keep in step.

## The solution: a fixture

Move the setup into a function, mark it with `@fixture`, and have each test ask for it by
name:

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

def test_multiple_items(cart):
    cart.add_item("Apple", 1.50)
    cart.add_item("Banana", 0.75)
    assert cart.total == 2.25
```

The setup now lives in one place, the `cart` function. The tests never call it
themselves; they list `cart` as a parameter and rustest supplies it.

## How fixtures work

When rustest is about to run `test_add_item(cart)`, it:

1. Reads the test's parameter names and sees `cart`.
2. Finds the fixture with that name and calls it.
3. Passes the return value to the test as the `cart` argument.
4. Runs the test.

The parameter name is the whole connection between a test and a fixture, so it has to
match the fixture's name exactly.

rustest calls the fixture again for every test that uses it, so each test gets its own
new, empty cart. Items one test adds never leak into the next, which keeps the tests
independent.

## Why use fixtures

### Less repeated code

Write the setup once and every test can use it:

```python
from rustest import fixture

class Database:
    def __init__(self):
        self.rows = {}

    def connect(self):
        self.connected = True

    def insert(self, table, row):
        self.rows.setdefault(table, []).append(row)

    def count(self, table):
        return len(self.rows.get(table, []))

    def query(self, table):
        return self.rows.get(table, [])

@fixture
def database():
    db = Database()
    db.connect()
    return db

# Every test can use database without repeating the setup
def test_insert_user(database):
    database.insert("users", {"name": "Alice"})
    assert database.count("users") == 1

def test_query_users(database):
    database.insert("users", {"name": "Alice"})
    users = database.query("users")
    assert len(users) == 1
```

### One place to change

When the setup changes, you change the fixture and every test that uses it follows:

<!--rustest.mark.skip-->
```python
from rustest import fixture

@fixture
def database():
    # Moved from SQLite to PostgreSQL? Only this function changes.
    db = PostgresDatabase()
    db.connect("test_db")
    return db
```

### Shorter tests

With setup moved out, a test contains only what it is testing:

<!--rustest.mark.skip-->
```python
def test_user_login(database, user):
    result = login(user.email, user.password)
    assert result.success is True
```

## A worked example: an API client

The same pattern applied to an API client that needs a base URL and a login token:

```python
from types import SimpleNamespace
from rustest import fixture

class APIClient:
    def __init__(self, base_url):
        self.base_url = base_url

    def authenticate(self, token):
        self.token = token

    def get(self, path):
        return {"name": "Alice"}

    def post(self, path, payload):
        return {"id": 1, **payload}

    def delete(self, path):
        return SimpleNamespace(success=True)

@fixture
def api_client():
    client = APIClient("https://api.example.com")
    client.authenticate("test_token")
    return client

def test_get_user(api_client):
    user = api_client.get("/users/1")
    assert user["name"] == "Alice"

def test_create_post(api_client):
    post = api_client.post("/posts", {"title": "Hello World"})
    assert post["id"] is not None

def test_delete_resource(api_client):
    result = api_client.delete("/posts/123")
    assert result.success is True
```

Each test gets a new client that is already authenticated, and none of them mention the URL
or the token.

## Cleaning up with `yield`

Some setup leaves something behind: a file on disk, an open connection. To clean it up,
`yield` the value instead of returning it, and put the cleanup after the `yield`:

```python
from rustest import fixture

@fixture
def temp_file():
    # SETUP: Create a file
    file = open("test.txt", "w")
    file.write("test data")
    file.close()

    # PROVIDE: Give the filename to the test
    yield "test.txt"

    # CLEANUP: Delete the file after the test
    import os
    os.remove("test.txt")

def test_read_file(temp_file):
    with open(temp_file, "r") as f:
        content = f.read()
    assert content == "test data"
    # The fixture deletes test.txt after this test finishes
```

A `yield` fixture runs in three parts:

1. The code before `yield` runs before the test.
2. The value after `yield` is passed to the test.
3. The code after `yield` runs after the test.

The cleanup runs whether the test passed or failed, so a failing test does not leave
`test.txt` behind.

## Built-in fixtures

rustest provides fixtures you can ask for without defining them. These three are the ones
you will use most.

### `tmp_path`: a temporary directory

```python
def test_create_file(tmp_path):
    # tmp_path is a pathlib.Path to an empty directory for this test
    file = tmp_path / "test.txt"
    file.write_text("hello world")

    assert file.read_text() == "hello world"
```

Each test gets its own empty directory, named after the test, so tests cannot trip over
each other's files. The directories are not deleted when the run ends: as in pytest, the
directories from the three most recent runs are kept so you can inspect what a failing
test wrote, and older ones are removed.

### `monkeypatch`: temporary changes

```python
import os

def test_with_env_var(monkeypatch):
    # Set an environment variable just for this test
    monkeypatch.setenv("API_KEY", "test_key_123")

    # Your code that reads API_KEY will see "test_key_123"
    assert os.getenv("API_KEY") == "test_key_123"
```

`monkeypatch` can set environment variables, attributes and dictionary entries for the
length of one test. When the test ends, every change is undone.

### `capsys`: captured output

```python
def test_print_message(capsys):
    print("Hello, World!")

    captured = capsys.readouterr()
    assert captured.out == "Hello, World!\n"
```

`capsys.readouterr()` returns everything the test has printed so far, with standard output
in `.out` and standard error in `.err`.

There are more built-in fixtures, including `tmp_path_factory`, `tmpdir`, `capfd`,
`caplog`, `cache`, `mocker`, `pytestconfig` and `recwarn`. The
[fixtures guide](fixtures.md) covers them.

## Fixtures that use other fixtures

A fixture can ask for another fixture the same way a test does, by naming it as a
parameter:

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
    # This fixture uses the database fixture
    return database.create_user("alice@example.com")

def test_user_posts(database, user):
    # This test uses both fixtures
    post = database.create_post(user, "Hello World")
    assert post.author == user
```

rustest works out the order: `user` needs `database`, so `database` runs first. Within one
test, each fixture runs once, so `test_user_posts` and the `user` fixture receive the same
`database` object.

## Common patterns

### Test data

```python
from rustest import fixture

class Database:
    def __init__(self):
        self.rows = {}

    def import_users(self, users):
        self.rows.setdefault("users", []).extend(users)

    def count(self, table):
        return len(self.rows.get(table, []))

@fixture
def database():
    return Database()

@fixture
def sample_users():
    return [
        {"name": "Alice", "email": "alice@example.com"},
        {"name": "Bob", "email": "bob@example.com"},
    ]

def test_import_users(sample_users, database):
    database.import_users(sample_users)
    assert database.count("users") == 2
```

### Configuration

```python
from types import SimpleNamespace
from rustest import fixture

def create_app(config):
    return SimpleNamespace(is_debug=config["debug"])

@fixture
def app_config():
    return {
        "debug": True,
        "database_url": "sqlite:///test.db",
        "api_key": "test_key",
    }

def test_app_startup(app_config):
    app = create_app(app_config)
    assert app.is_debug is True
```

### A fake in place of a real service

Your code may call something you do not want a test to touch, such as a service that
sends real email. A fixture can use `monkeypatch` to swap in a fake that records what it
was asked to do:

```python
from rustest import fixture
from types import SimpleNamespace

# The collaborator your code calls out to
emails = SimpleNamespace(send=lambda to, subject, body: None)

def signup(email, password):
    emails.send(to=email, subject="Welcome!", body="Thanks for signing up")

@fixture
def mock_email_service(monkeypatch):
    sent_emails = []

    def fake_send_email(to, subject, body):
        sent_emails.append({"to": to, "subject": subject})

    monkeypatch.setattr(emails, "send", fake_send_email)
    return sent_emails

def test_signup_sends_email(mock_email_service):
    signup("alice@example.com", "password")
    assert len(mock_email_service) == 1
    assert mock_email_service[0]["subject"] == "Welcome!"
```

After the test, `monkeypatch` puts the real `emails.send` back.

## When to use a fixture

Use a fixture when:

- several tests need the same setup
- something needs cleaning up afterwards, such as a file or a connection
- the setup is long enough to hide what the test is checking

Leave the setup in the test when only one test uses it. A fixture for a single test adds a
place to look without saving any code.

## What's next?

With setup in one place, the next step is running one test over many inputs:

[Parametrization](intro-parametrization.md)

Or see how to organize a larger suite:

[Organizing your tests](intro-organizing.md)

For fixture scopes, `autouse`, `conftest.py` and the rest of the fixture machinery:

[Fixtures guide](fixtures.md)
