# SPDX-License-Identifier: Apache-2.0

"""Report a Python program's values as it ends.

:mod:`ocura_oss.observe` copies this file to a temporary directory as
``sitecustomize.py``, which Python imports before the program. It undoes what got it
imported, so the program sees the environment and import path it would have without
it. Nothing here imports a module the program could have its own version of, and the
syntax is kept to what older versions of Python accept.
"""

import os
import sys

_SCALARS = (bool, int, float, str, type(None))
_LONGEST = 65536


class Unreadable(Exception):
    """Says why a value has no recorded text. Its message never contains the value."""


def describe(value):  # type: ignore[no-untyped-def]
    """Return the type name and text of *value*, or raise Unreadable.

    Only plain values and lists of them have one. A table could hold anything,
    including a credential that nobody named.
    """
    kind = type(value)
    module = kind.__module__
    name = kind.__name__ if module in ("builtins", "datetime") else module + "." + kind.__name__
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, getattr(numpy, "generic", ())):
        value = value.item()
    if type(value) is str:
        text = value
    elif type(value) is bool:
        text = "true" if value else "false"
    elif module == "datetime" and hasattr(value, "isoformat"):
        text = value.isoformat()
    elif _plain(list(value) if type(value) is tuple else value):
        text = repr(value)
    else:
        raise Unreadable("has type " + name + ", and only plain values and lists are recorded")
    if not recordable(text):
        raise Unreadable("is not text that can be recorded")
    return name, text


def recordable(text):  # type: ignore[no-untyped-def]
    try:
        return len(text.encode("utf-8")) <= _LONGEST
    except UnicodeEncodeError:
        return False


def _plain(value):  # type: ignore[no-untyped-def]
    return type(value) in _SCALARS or (type(value) is list and all(map(_plain, value)))


def _start(names, script, report, pythonpath):  # type: ignore[no-untyped-def]
    here = os.path.dirname(report)
    sys.path[:] = [entry for entry in sys.path if entry != here]
    sys.path_importer_cache.pop(here, None)
    if pythonpath is None:
        os.environ.pop("PYTHONPATH", None)
    else:
        os.environ["PYTHONPATH"] = pythonpath
    try:
        # Only the first process reports; an empty file says that it started.
        open(report, "xb").close()
    except OSError:
        return
    import atexit

    process, opener, parsed = os.getpid(), open, {}

    def finish():  # type: ignore[no-untyped-def]
        if os.getpid() != process:
            return  # a fork of the program, not the program
        try:
            found = {}
            for key, (kind, target) in names.items():
                if not _is_main(script):
                    found[key] = (None, None, "another program ran")
                elif kind == "argparse":
                    absent = (None, None, "argparse did not return it")
                    found[key] = parsed.get(target, absent)
                else:
                    found[key] = _outcome(lambda target=target: _variable(target))
            with opener(report, "wb") as file:
                file.write(ascii(found).encode("ascii"))
        except BaseException:  # noqa: BLE001 - reading must never disturb the program
            pass

    atexit.register(finish)
    wanted = {target for kind, target in names.values() if kind == "argparse"}
    if wanted:
        _watch_argparse(wanted, parsed)


def _is_main(script):  # type: ignore[no-untyped-def]
    main = sys.modules.get("__main__")
    name = getattr(getattr(main, "__spec__", None), "name", None)
    # Python removes a script's __file__ before it calls exit handlers.
    folder, base = os.path.split(getattr(getattr(main, "__loader__", None), "path", None) or "")
    if base == "__main__.py" and name in (None, "__main__"):
        base = os.path.basename(folder)  # a directory or archive
    return name in (script, script + ".__main__") or base == os.path.basename(script)


def _outcome(read):  # type: ignore[no-untyped-def]
    """Return the type, text, and reason for what *read* returns."""
    try:
        return describe(read()) + (None,)
    except Unreadable as exc:
        return None, None, str(exc)
    except BaseException as exc:  # noqa: BLE001 - the value's own code can raise anything
        return None, None, "could not be read: " + type(exc).__name__


def _variable(target):  # type: ignore[no-untyped-def]
    module, _, path = target.rpartition(":")
    wanted = object()
    found = sys.modules.get(module or "__main__")
    if found is None:
        raise Unreadable("the program did not import " + module)
    for name in path.split("."):
        # A dict or module is looked into directly, so nothing is created or imported.
        inside = vars(found) if isinstance(found, type(sys)) else found
        if isinstance(inside, dict):
            found = dict.get(inside, name, wanted)
        else:
            found = getattr(inside, name, wanted)
        if found is wanted:
            raise Unreadable("not defined when the program ended")
    return found


def _watch_argparse(wanted, parsed):  # type: ignore[no-untyped-def]
    """Keep what argparse returns, once the program itself imports argparse."""

    depth = [0]

    def wrap(original):  # type: ignore[no-untyped-def]
        def parse(*args, **options):  # type: ignore[no-untyped-def]
            depth[0] += 1
            try:
                result = original(*args, **options)
            finally:
                depth[0] -= 1
            if not depth[0]:  # a subcommand's parser has only some of the values
                try:
                    values = vars(result[0])
                    for name in wanted.intersection(values):
                        item = _outcome(lambda name=name: values[name])
                        if parsed.setdefault(name, item) != item:
                            parsed[name] = (None, None, "argparse returned different values")
                except Exception:  # noqa: BLE001 - reading must never disturb the program
                    pass
            return result

        for name in ("__module__", "__name__", "__qualname__", "__doc__"):
            setattr(parse, name, getattr(original, name))
        return parse

    def patch(module):  # type: ignore[no-untyped-def]
        parser = getattr(module, "ArgumentParser", None)
        for name in ("parse_known_args", "parse_known_intermixed_args"):
            if hasattr(parser, name):
                setattr(parser, name, wrap(getattr(parser, name)))

    class Finder:
        def find_spec(self, name, path=None, target=None):  # type: ignore[no-untyped-def]
            if name != "argparse":
                return None
            sys.meta_path.remove(self)
            for finder in sys.meta_path:
                spec = finder.find_spec(name, path, target)
                if spec is not None:
                    break
            else:
                return None
            loader = spec.loader
            if hasattr(loader, "exec_module") and not isinstance(loader, type):
                run = loader.exec_module

                def exec_module(module):  # type: ignore[no-untyped-def]
                    run(module)
                    patch(module)

                loader.exec_module = exec_module
            return spec

    if "argparse" in sys.modules:
        patch(sys.modules["argparse"])
    else:
        sys.meta_path.insert(0, Finder())
