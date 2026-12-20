"""Keep invalidated method reviews historical even if a later index restores the same body."""
import ast

from sqlalchemy import select

from app.agents.scenario_checks import accessor_role
from app.agents.scenario_decorators import method_owners, owner_identity
from app.models import Scenario
from app.tools.hash_utils import sha256_text


def invalidate_changed_owners(db, project_id, inventory, revision):
    rows = db.scalars(select(Scenario).where(Scenario.project_id == project_id, Scenario.deleted.is_(False)))
    trees = {}
    identities = {}
    for row in rows:
        source = row.source
        name, file = source["name"], source["file"]
        if "." not in name or source.get("owner_superseded") or source["version"] == revision:
            continue
        role = source.get("accessor") or accessor_role(source["code"])
        key = (file, name, role)
        if key not in identities:
            content = inventory.get(file, {}).get("content", "")
            try:
                if file not in trees:
                    trees[file] = ast.parse(content)
                tree = trees[file]
                matches = [owner_identity(tree, owner, method)[0]
                           for owner, method in method_owners(tree, name)
                           if accessor_role(ast.unparse(method)) == role]
                identities[key] = matches[0] if len(matches) == 1 else None
            except (SyntaxError, RecursionError, ValueError, IndexError):
                identities[key] = None
        if not source.get("owner_key") or source["owner_key"] != identities[key]:
            row.source = {**source, "owner_superseded": revision}
            row.fingerprint = sha256_text(f"superseded-owner:{row.id}")
