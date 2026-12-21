import pytest
import os
import sys
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

@pytest.fixture
def temp_dir():
    temp_path = tempfile.mkdtemp()
    yield temp_path
    shutil.rmtree(temp_path, ignore_errors=True)

@pytest.fixture
def sample_data():
    return {
        'sessions': [
            {'id': 'test-1', 'source': 'test source 1', 'ts': '2025-01-01T10:00:00', 'count': 5},
            {'id': 'test-2', 'source': 'test source 2', 'ts': '2025-01-02T10:00:00', 'count': 3},
        ],
        'keywords': ['keyword1', 'keyword2', 'keyword3'],
        'combinations': [
            {'keyword': 'test OR example', 'source': 'test', 'ts': '2025-01-01T10:00:00'},
        ]
    }

@pytest.fixture
def mock_db_path(temp_dir):
    return os.path.join(temp_dir, 'test_keywords.db')
