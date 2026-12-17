"""Effect guards precede effects under their owner lock, including inherited locks."""

import ast
from pathlib import Path
from typing import TypeGuard

import beliefs

# Inspect the imported package so a patched package copy is actually judged.
SRC = Path(beliefs.__file__).resolve().parent
MODULES = ("corpus.py", "relocation.py", "root.py", "holdings/boundary.py", "world/_base_repin.py")
EFFECTS = {
    "_settle",
    "recover",
    "add",
    "execute",
    "_execute",
    "_execute_fulfilling",
    "execute_fulfilling",
    "execute_fulfilling_guarded",
    "append_intent",
    "publish_fulfilling",
    "_store_append_intent",
    "_store_publish_fulfilling",
}
HELPERS = {
    "commit_fulfilling",
    "_add_locked",
    "_replace_locked",
    "_delete_locked",
    "_revise_dataset_locked",
    "_append_operation_intent",
    "_publish_operation_report",
}
GUARDS = {"_require_pins_agree", "require_pins_agree"}
# These methods inherit the root lock; every production caller is checked below.
INHERITED = {("corpus.py", name) for name in HELPERS} | {("root.py", "_execute"), ("root.py", "_execute_fulfilling")}
# Set insertion has no corpus effect. Keep receiver names explicit.
READ_ONLY = {
    "finding_reasons",
    "findings",
    "seen_ids",
    "seen_uids",
    "seen_paths",
    "seen_deprecated_ids",
    "retracted",
    "members",
    "nxt",
}
# Generic executor/lifecycle primitives have no profile. The holdings primitive is
# only wired through the seam whose policy boundary is checked separately below.
PRIMITIVES = {
    ("root.py", "init_world_root"),
    ("root.py", "_store_publish_fulfilling"),
    ("root.py", "_store_append_intent"),
}


def name(call):
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


def calls(node):
    return [item for item in ast.walk(node) if isinstance(item, ast.Call)]


def is_effect(call):
    if name(call) not in EFFECTS | HELPERS:
        return False
    return not (
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id in READ_ONLY
    )


def lock_scope(node: ast.AST) -> TypeGuard[ast.With]:
    return isinstance(node, ast.With) and any(
        (isinstance(item.context_expr, ast.Attribute) and item.context_expr.attr == "_operation")
        or (
            isinstance(item.context_expr, ast.Call)
            and name(item.context_expr) in {"_both_locks", "_operation_lock_for", "corpus_lock"}
        )
        for item in node.items
    )


def first_guards(body):
    result = []
    for statement in body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
            continue  # A docstring is not an effect.
        if (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Call)
            and name(statement.value) in GUARDS
        ):
            result.append(statement.value)
        else:
            break
    return result


def base_repin_guard(fn):
    # Compare the control structure as well as call order. A check under a
    # conditional or a replacement outside the checked loop must fail closed.
    if ("root.py", "apply_base_repin") in PRIMITIVES:
        return False
    expected = ast.parse("""
authority.require("lifecycle")
rows = parse_request(request, sha256, authority.actor, world_id)
with _repin_holds(world_id, world_root, corpus_roots, write_root, available, write_profile) as offline:
    bound = offline.bind(authority.actor, request, rows, CONSUMER_TAG, write_intent_digest)
    factory = durable_executor_factory()
    if not callable(getattr(factory, "recover", None)):
        raise RepinRefused("registered recovery unavailable")
    for path in corpus_roots:
        mark_root_unresolved(path)
        factory.recover(path)
    items = offline.settled(bound, authority.actor, request)
    offline.recheck(items, bound)
    for item in items:
        if item.registration is not None:
            continue
        path = item.holder.root
        offline.recheck([item], bound)
        mark_root_unresolved(path)
        factory(path).execute([replacement(item.pair)])
    return offline.receipt(bound, authority.actor, request, sha256)
""")
    body = fn.body[1:] if ast.get_docstring(fn) else fn.body
    return [ast.dump(n) for n in body] == [ast.dump(n) for n in expected.body]


def repin_holds_guard(fn):
    # Each context must survive through the yield, except the engine probes.
    expected = ast.parse("""
ordered = _order_by_operation_lock(corpus_roots)
with ExitStack() as holds:
    for path in ordered:
        holds.callback(claim_chain(path, "write root").release)
    holds.enter_context(_world_lock(world_root))
    chain = holds.enter_context(_detached_world_read(config, writable=True))
    for path in ordered:
        holds.enter_context(_operation_lock_for(path))
    for path in ordered:
        with _existing_guard(path, "corpus", True):
            pass
    yield Offline(config, managed, write_root, available, write_profile, _log_seam(), chain.tip)
""")
    return [ast.dump(n) for n in fn.body[-2:]] == [ast.dump(n) for n in expected.body]


def violations(module, tree):
    failures = []
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for fn in [item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef)]:
        effects = [call for call in calls(fn) if is_effect(call)]
        if module == "root.py" and fn.name == "_repin_holds" and not repin_holds_guard(fn):
            failures.append("root.py:_repin_holds: missing or reordered offline holds")
        if module == "root.py" and fn.name == "apply_base_repin":
            if not base_repin_guard(fn):
                failures.append("root.py:apply_base_repin: unguarded recovery or replacement")
            continue
        if not effects:
            continue
        key = module, fn.name
        parent = parents[fn]
        if module == "corpus.py" and isinstance(parent, ast.ClassDef):
            if parent.name == "_SettlingHold" and fn.name == "__enter__":
                # Context entry is effectful: the raw lock and pin guard must
                # dominate settlement, including entry through _both_locks.
                guarded = next((node for node in fn.body if isinstance(node, ast.Try)), None)
                if (
                    ast.unparse(fn.body[0]) != "self._lock.__enter__()"
                    or guarded is None
                    or not first_guards(guarded.body)
                    or any(call not in calls(guarded) for call in effects)
                    or any(call.lineno <= first_guards(guarded.body)[-1].lineno for call in effects)
                ):
                    failures.append("corpus.py:__enter__: recovery lacks prior check under raw lock")
                continue
            if parent.name == "CorpusWriter" and fn.name == "repin_domain":
                holds = [
                    node
                    for node in fn.body
                    if isinstance(node, ast.With)
                    and any(ast.unparse(item.context_expr) == "state.lock" for item in node.items)
                ]
                valid = False
                if len(holds) == 1:
                    hold = holds[0]
                    statements = [ast.unparse(node) for node in hold.body]
                    recover = [call for call in calls(hold) if name(call) == "recover"]
                    execute = [call for call in calls(hold) if name(call) == "execute"]
                    reads = [call for call in calls(hold) if name(call) == "_decode_manifest"]
                    checks = [call for call in calls(hold) if name(call) == "_pins_mismatch"]
                    refusals = [
                        node
                        for node in hold.body
                        if isinstance(node, ast.If)
                        and ast.unparse(node.test) == "scope != 'none'"
                        and len(node.body) == 1
                        and isinstance(node.body[0], ast.Raise)
                    ]
                    valid = (
                        statements[:2] == ["state.unresolved = True", "state.recover(self.root)"]
                        and len(recover) == len(execute) == len(reads) == len(checks) == len(refusals) == 1
                        and all(effect in calls(hold) for effect in effects)
                        and recover[0].lineno
                        < reads[0].lineno
                        < checks[0].lineno
                        < refusals[0].lineno
                        < execute[0].lineno
                    )
                if not valid:
                    failures.append("corpus.py:repin_domain: lock, invalidation, recovery or settled-pin guard missing")
                continue
            if parent.name == "CorpusWriter" and fn.name == "_settle":
                # The only caller is the checked context entry. Recovery can
                # change pins; its result must be checked before rebuilding or
                # claiming settlement. This route has no independent raw lock.
                guards = [call for call in calls(fn) if name(call) in GUARDS]
                reconstruct = [call for call in calls(fn) if name(call) == "_reconstruct"]
                clears = [
                    node
                    for node in ast.walk(fn)
                    if isinstance(node, ast.Assign)
                    and any(ast.unparse(target) == "state.unresolved" for target in node.targets)
                ]
                if (
                    len(guards) != 1
                    or len(reconstruct) != 1
                    or len(clears) != 1
                    or not all(
                        call.lineno < guards[0].lineno < reconstruct[0].lineno < clears[0].lineno for call in effects
                    )
                ):
                    failures.append("corpus.py:_settle: recovery result cleared without a post-recovery pin check")
                continue
        # DurableOperationPort.execute is policy, DurableExecutor.execute is the primitive.
        if isinstance(parent, ast.ClassDef) and module == "corpus.py":
            if parent.name == "_RoutedExecutor" and fn.name == "execute":
                # Executor primitive: callers are guarded; fulfilling publication is checked separately.
                assert any(name(call) == "commit_fulfilling" for call in calls(fn))
                continue
            if parent.name == "OperationWrites" and fn.name == "add":
                assert ast.unparse(fn.body[-1]) == "return self._run(lambda: self._writer.add(node))"
                continue
        if key in PRIMITIVES or (
            module == "root.py"
            and fn.name == "execute"
            and isinstance(parent, ast.ClassDef)
            and parent.name == "DurableExecutor"
        ):
            continue
        if key in INHERITED:
            if not first_guards(fn.body):
                failures.append(f"{module}:{fn.name}: inherited lock lacks first pin check")
            continue
        for effect in effects:
            ancestor = parents[effect]
            while ancestor is not fn and not lock_scope(ancestor):
                ancestor = parents[ancestor]
            guards = first_guards(ancestor.body) if lock_scope(ancestor) else []
            if not guards or any(guard.lineno >= effect.lineno for guard in guards):
                failures.append(f"{module}:{fn.name}:{effect.lineno}: effect lacks prior check under lock")
            if module == "relocation.py" and guards:
                assert isinstance(ancestor, ast.With)
                lock = ancestor.items[0].context_expr
                assert isinstance(lock, ast.Call)
                if {ast.unparse(g.func.value) for g in guards} != {ast.unparse(arg) for arg in lock.args}:
                    failures.append(f"{module}:{fn.name}: both locked writers must recheck")
    return failures


def test_every_effect_and_inherited_lock_route_rechecks_before_effects():
    failures = []
    for module in MODULES:
        failures.extend(violations(module, ast.parse((SRC / module).read_text())))
    assert failures == [], "\n".join(failures)


def test_holdings_uses_one_guarded_intent_and_publication_route_and_the_shared_lock():
    tree = ast.parse((SRC / "holdings/boundary.py").read_text())
    sites = {method: [] for method in ("append_intent", "publish_fulfilling")}
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef):
            for call in calls(fn):
                if name(call) in sites:
                    sites[name(call)].append(fn.name)
    assert sites == {"append_intent": ["_append"], "publish_fulfilling": ["_publish_record"]}
    root = ast.parse((SRC / "root.py").read_text())
    seam = next(call for call in calls(root) if name(call) == "StoreActSeam")
    assert {
        key.arg: ast.unparse(key.value)
        for key in seam.keywords
        if key.arg in {"corpus_lock", "append_intent", "publish_fulfilling"}
    } == {
        "corpus_lock": "_holdings_corpus_lock",
        "append_intent": "_store_append_intent",
        "publish_fulfilling": "_store_publish_fulfilling",
    }
    adapter = next(fn for fn in root.body if isinstance(fn, ast.FunctionDef) and fn.name == "_holdings_corpus_lock")
    assert any(
        lock_scope(node) and ast.unparse(node.items[0].context_expr) == "_operation_lock_for(root)"
        for node in ast.walk(adapter)
    )


def test_inventory_detects_late_checks_and_missing_lock_ownership():
    valid = "def add(self, node):\n    with self._operation:\n        self._require_pins_agree()\n        self._corpus.add(node)\n"
    assert violations("corpus.py", ast.parse(valid)) == []
    late = valid.replace("        self._require_pins_agree()\n", "") + "        self._require_pins_agree()\n"
    assert violations("corpus.py", ast.parse(late))
    unlocked = valid.replace("    with self._operation:\n", "").replace("        ", "    ")
    assert violations("corpus.py", ast.parse(unlocked))


def test_local_finding_aggregation_is_not_a_corpus_effect():
    assert (
        violations(
            "corpus.py",
            ast.parse(
                "def check():\n    finding_reasons = bearer_or_retrieval.setdefault(key, set())\n    finding_reasons.add(reason)\n"
            ),
        )
        == []
    )
    assert violations("corpus.py", ast.parse("def add():\n    self._corpus.add(node)\n"))


def test_context_entry_and_recovery_are_in_the_effect_inventory():
    source = (SRC / "corpus.py").read_text()
    tree = ast.parse(source)
    settlement_sites = [call for call in calls(tree) if name(call) == "_settle"]
    assert len(settlement_sites) == 1  # __enter__ owns all settlement.
    assert is_effect(settlement_sites[0])
    assert violations("corpus.py", tree) == []
    for before, after in (
        ("            self._writer._require_pins_agree()\n", ""),
        ("        self._lock.__enter__()\n", "        pass\n"),
        ("        self._require_pins_agree()\n        self._reconstruct()", "        self._reconstruct()"),
    ):
        assert before in source
        assert violations("corpus.py", ast.parse(source.replace(before, after)))
    assert violations("corpus.py", ast.parse("def unguarded(writer):\n    writer._settle()\n"))
    root = ast.parse((SRC / "root.py").read_text())
    factory = next(
        node for node in root.body if isinstance(node, ast.ClassDef) and node.name == "_DurableExecutorFactory"
    )
    recover = next(node for node in factory.body if isinstance(node, ast.FunctionDef) and node.name == "recover")
    assert any(name(call) == "read_chain" for call in calls(recover))


def test_repin_guard_detects_each_removed_or_reordered_boundary():
    source = (SRC / "corpus.py").read_text()
    start = source.index("    def repin_domain(")
    end = source.index("    def _stage_record(", start)
    method = source[start:end]
    for before, after in (
        ("with state.lock:", "with other_lock:"),
        ("state.unresolved = True", "state.unresolved = False"),
        ("            state.recover(self.root)\n", ""),
        ("_pins_mismatch(manifest.profile, self._profile)", "ignored_check(manifest.profile, self._profile)"),
        ('if scope != "none":', "if False:"),
        (
            "            state.unresolved = True\n            state.recover(self.root)",
            "            state.recover(self.root)\n            state.unresolved = True",
        ),
    ):
        assert before in method
        altered = source[:start] + method.replace(before, after) + source[end:]
        assert violations("corpus.py", ast.parse(altered)), before


def test_base_repin_guard_detects_missing_and_moved_boundaries():
    source = (SRC / "root.py").read_text()
    body = source[source.index("def apply_base_repin(") : source.index("def open_world_detached(")]
    assert not violations("root.py", ast.parse(body))
    for call in (
        "_repin_holds",
        "mark_root_unresolved",
        "factory.recover",
        "offline.settled",
        "offline.recheck",
        "replacement",
        "execute",
        "offline.receipt",
    ):
        assert call in body
        assert violations("root.py", ast.parse(body.replace(call, "unchecked")))
    moved = body.replace("        offline.recheck(items, bound)", "        pass") + "    offline.recheck(items,bound)"
    assert violations("root.py", ast.parse(moved))


def settled_guard(source):
    tree = ast.parse(source)
    methods = {fn.name: fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)}
    replacement = methods["replacement"].body
    if len(replacement) != 1 or ast.unparse(replacement[0]) != (
        "return ReplaceOp('corpus.yaml', pair.after, sha256(pair.before).hexdigest())"
    ):
        return False
    settled = methods["settled"].body
    if len(settled) != 3 or ast.unparse(settled[0]) != "observed = self.inspect(bound, readback=readback)":
        return False
    if ast.unparse(settled[-1]) != "return observed":
        return False
    inspect = methods["inspect"].body
    recheck = methods["recheck"].body
    receipt = methods["receipt"].body
    if not (
        len(inspect) == 6
        and isinstance(inspect[2], ast.For)
        and ast.unparse(inspect[2].iter) == "self.config.corpus_roots"
        and len(inspect[2].body) == 2
        and isinstance(inspect[2].body[0], ast.Try)
        and len(inspect[2].body[0].body) == 1
        and ast.unparse(inspect[2].body[0].body[0]) == "item = self.observe(path, admissions, bound, readback)"
        and ast.unparse(inspect[2].body[1]) == "observed.append(item)"
        and ast.unparse(inspect[4]) == "q.check_set([o.holder for o in observed])"
        and len(recheck) == 2
        and isinstance(recheck[1], ast.For)
        and ast.unparse(recheck[1].iter) == "items"
        and len(recheck[1].body) == 3
        and ast.unparse(recheck[1].body[1]) == "current = self.observe(path, admissions, bound, False)"
        and isinstance(recheck[1].body[2], ast.If)
        and ast.unparse(recheck[1].body[2].test)
        == "current.chain.tip != item.chain.tip or current.holder.row != item.holder.row"
        and isinstance(recheck[1].body[2].body[0], ast.Raise)
        and len(receipt) == 3
        and isinstance(receipt[1], ast.For)
        and ast.unparse(receipt[1].iter) == "self.settled(bound, actor, data, readback=True)"
    ):
        return False
    observe = methods["observe"]
    steps = [ast.unparse(stmt) for stmt in observe.body]
    refusal = next(
        (
            i
            for i, node in enumerate(observe.body)
            if isinstance(node, ast.If)
            and ast.unparse(node.test)
            == "raw != (pair.after if registration else pair.before) or (readback and (not registration))"
            and len(node.body) == 1
            and isinstance(node.body[0], ast.Raise)
        ),
        None,
    )
    return (
        refusal is not None
        and any("registration = suffix(" in step for step in steps[:refusal])
        and (
            "holder = q.qualify(path, pair, files, tip, self.managed, self.available, "
            "self.writer if path == self.write_root else None, readback=readback)"
        )
        in steps[refusal + 1 :]
        and any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "self.request(actor, observed) != data"
            and isinstance(node.body[0], ast.Raise)
            for node in methods["settled"].body
        )
    )


def test_settled_pin_refusal_and_full_qualification_are_required():
    source = (SRC / "world/_base_repin.py").read_text()
    assert settled_guard(source)
    for before, after in (
        ("raw !=", "raw =="),
        ("q.qualify", "unchecked"),
        ("q.check_set", "unchecked"),
        ("registration = suffix", "registration = unchecked"),
        ("observed) != data", "observed) == data"),
    ):
        assert not settled_guard(source.replace(before, after))


def test_base_repin_holds_guard_checks_each_acquisition_and_order():
    source = (SRC / "root.py").read_text()
    body = source[source.index("def _repin_holds(") : source.index("def prepare_base_repin(")]
    assert not violations("root.py", ast.parse(body))
    for call in ("claim_chain", "_world_lock", "_detached_world_read", "_operation_lock_for", "_existing_guard"):
        assert call in body
        assert violations("root.py", ast.parse(body.replace(call, "unchecked"))), call
    lock = "holds.enter_context(_operation_lock_for(path))"
    assert violations("root.py", ast.parse(body.replace(lock, "pass")))
    world = "holds.enter_context(_world_lock(world_root))"
    detached = "chain = holds.enter_context(_detached_world_read(config, writable=True))"
    swapped = body.replace(world, "placeholder").replace(detached, world).replace("placeholder", detached)
    assert swapped != body
    assert violations("root.py", ast.parse(swapped))


def test_base_repin_guard_requires_inspection_and_preimage():
    source = (SRC / "world/_base_repin.py").read_text()
    for before, after in (
        ("sha256(pair.before)", "sha256(pair.after)"),
        ("self.inspect(bound, readback=readback)", "[]"),
        ("self.observe(path, admissions, bound, readback)", "unchecked()"),
        ("self.observe(path, admissions, bound, False)", "item"),
        ("current.chain.tip != item.chain.tip", "False"),
        ("self.writer if path == self.write_root else None", "None"),
        ("self.settled(bound, actor, data, readback=True)", "[]"),
    ):
        assert before in source
        assert not settled_guard(source.replace(before, after)), before
