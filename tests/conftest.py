import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings, load_settings  # noqa: E402


@pytest.fixture
def settings() -> Settings:
    """The real config, with fixed profile and ratings so tests don't depend on your edits."""
    loaded = load_settings()
    loaded.profile = {
        "graduation_date": "May 2027",
        "skills": ["Python", "Java", "C", "SQL", "JavaScript", "TypeScript", "React", "FastAPI", ".NET", "Docker", "Git"],
        "keywords": ["ETL", "healthcare"],
    }
    loaded.ratings = {}
    return loaded
