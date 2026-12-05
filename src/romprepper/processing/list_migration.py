"""Copy legacy CSVs into standard XDG storage without replacement."""

import os
from dataclasses import dataclass

from .files import UnsafePath, create_destination_directory, open_directory, verify_output
from .game_lists import inspect_output
from .plans import Action, Request, execute_copy, preview


@dataclass(frozen=True)
class Migration:
    copied: int = 0
    already_present: int = 0
    conflicts: int = 0
    errors: int = 0


def migrate_legacy_lists(source, destination, cancellation):
    if source is None or source == destination:
        return Migration()
    try:
        with open_directory(source) as directory, os.scandir(directory) as entries:
            names = []
            for entry in entries:
                cancellation.check()
                if entry.name.lower().endswith(".csv") and entry.is_file(follow_symlinks=False):
                    names.append(entry.name)
    except FileNotFoundError:
        return Migration()
    except OSError:
        return Migration(errors=1)

    copied = present = conflicts = errors = 0
    for name in sorted(names):
        cancellation.check()
        original, target = source / name, destination / name
        try:
            location = inspect_output(target)
            if location.existing is not None:
                if verify_output(target, cancellation, source=original).equivalent is True:
                    present += 1
                else:
                    conflicts += 1
                continue
            if location.anchor != destination:
                create_destination_directory(location.anchor, destination, cancellation,
                                             root_identity=location.identity)
            plan = preview((Request(Action.COPY, original, target),), destination, cancellation)
            plan.revalidate(cancellation)
            execute_copy(plan, 0, cancellation)
            copied += 1
        except (UnsafePath, OSError):
            errors += 1
    return Migration(copied, present, conflicts, errors)
