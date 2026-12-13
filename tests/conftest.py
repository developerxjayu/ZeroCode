import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake import FakeProvider  # noqa: E402

from zerocode.agent import Agent  # noqa: E402
from zerocode.providers import ProviderClient, Registry  # noqa: E402
from zerocode.secrets import Secrets  # noqa: E402
from zerocode.storage import Store  # noqa: E402


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Every test gets its own HOME and data directory."""
    user = tmp_path / "home"
    (user / ".zerocode").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("ZEROCODE_HOME", str(user / ".zerocode"))
    return user


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "app.py").write_text("def greet():\n    return 'hello'\n")
    return folder


class Harness:
    def __init__(self, data: Path, root: Path, script=None, mode="build", decision="once"):
        self.fake = FakeProvider(script)
        self.store = Store(data)
        self.secrets = Secrets(data)
        self.registry = Registry(self.store, self.secrets, ProviderClient(self.fake.transport()))
        self.provider = self.registry.add_custom("Test", "test-key-123456", "https://example.test/v1")
        self.registry.add_manual_model(self.provider.id, "test-model")
        settings = self.store.load_settings()
        settings.default_model = [self.provider.id, "test-model"]
        self.store.save_settings(settings)
        self.events = []
        self.asked = []
        self.decision = decision
        self.sleeps = []
        self.agent = Agent(self.store, self.registry, self.events.append, self.approve, self.sleep)
        self.session = self.store.create_session(str(root), mode)

    async def approve(self, request):
        self.asked.append(request)
        return self.decision(request) if callable(self.decision) else self.decision

    async def sleep(self, seconds):
        self.sleeps.append(seconds)

    def configure(self, **changes):
        settings = self.store.load_settings()
        for name, value in changes.items():
            if hasattr(settings.ai, name):
                setattr(settings.ai, name, value)
            else:
                setattr(settings, name, value)
        self.store.save_settings(settings)

    async def run(self, text="do it"):
        return await self.agent.run(self.session, text)

    def of(self, kind):
        return [e.data for e in self.events if e.type == kind]


@pytest.fixture
def harness(home, project):
    def make(script=None, **kwargs):
        return Harness(home / ".zerocode", project, script, **kwargs)
    return make
