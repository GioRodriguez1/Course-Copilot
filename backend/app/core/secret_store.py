"""SecretStore — secure credential storage for GitLab Personal Access Tokens.

============================= STUDENT WORK (§9.3) =============================
The starter ships ONLY this interface, wired into the repo-fetch code path
(app/core/ingestion/repo_fetch.py). Implementing real encryption-at-rest is
required student work.

Requirements your implementation must meet:

- The raw token must NEVER appear in plaintext at rest — not in the
  database (the `credentials` table ships for your use), not in config
  files, not in logs. Grading plants a known token and greps the running
  container's persisted state for it.
- A single stored PAT (credential_ref="gitlab-pat") is sufficient: GitLab
  PATs are account-scoped, so one token covers the personal lecture repo
  and any project repos the student can access.
- How you encrypt, where the key lives, and how you expose save/get to the
  UI is your design to make — and to justify.
===============================================================================
"""

from sqlalchemy.orm import Session


class SecretStore:
    def __init__(self, db: Session) -> None:
        self.db = db

    def save(self, credential_ref: str, token: str) -> None:
        raise NotImplementedError(
            "SecretStore.save is required student work (spec §4.5/§9.3): "
            "store the token encrypted at rest in the `credentials` table."
        )

    def get(self, credential_ref: str) -> str:
        raise NotImplementedError(
            "SecretStore.get is required student work (spec §4.5/§9.3): "
            "retrieve and decrypt the token stored by save()."
        )
