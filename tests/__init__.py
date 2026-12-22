"""Test package. Points every server key at a throwaway folder, so tests never write to a real config folder."""
import os
import tempfile

os.environ.setdefault("MAHIKI_AUDIT_KEY", os.path.join(tempfile.mkdtemp(prefix="mahiki-test-key-"), "audit.key"))
os.environ.setdefault("MAHIKI_CREDIT_KEY", os.path.join(tempfile.mkdtemp(prefix="mahiki-test-key-"), "credit.key"))
os.environ.setdefault("MAHIKI_BACKUP_KEY", os.path.join(tempfile.mkdtemp(prefix="mahiki-test-key-"), "backup.key"))
