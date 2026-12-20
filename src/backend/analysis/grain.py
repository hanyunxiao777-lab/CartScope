"""Track order amounts and uniqueness through SQLGlot's resolved scopes."""

from dataclasses import dataclass

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope


@dataclass
class Shape:
    measures: set
    keys: set
    expanded: bool = False


def validate_grain(root, error):
    catalog = {
        "sales": Shape({"amount", "units"}, {"order_key"}),
        "items": Shape(set(), set()),
        "products": Shape(set(), {"sku"}),
        "buyers": Shape(set(), {"buyer_key"}),
    }
    resolved = {}
    for scope in traverse_scope(root):
        stmt = scope.expression
        if not isinstance(stmt, exp.Select):
            children = [resolved.get(id(x)) for x in scope.union_scopes]
            resolved[id(scope)] = Shape(
                set().union(*(x.measures for x in children if x)), set(), True
            )
            continue
        sources = {
            alias.lower(): resolved.get(id(obj), Shape(set(), set()))
            if isinstance(obj, Scope)
            else catalog.get(obj.name.lower(), Shape(set(), set()))
            for alias, (_, obj) in scope.selected_sources.items()
        }
        joins = stmt.args.get("joins", [])

        def unique(alias, shape):
            for join in joins:
                if join.this.alias_or_name.lower() != alias:
                    continue
                if any(
                    x.name.lower() in shape.keys for x in join.args.get("using", [])
                ):
                    return True
                on = join.args.get("on")
                if on and not on.find(exp.Or):
                    for eq in on.find_all(exp.EQ):
                        for x, y in [(eq.left, eq.right), (eq.right, eq.left)]:
                            if (
                                isinstance(x, exp.Column)
                                and isinstance(y, exp.Column)
                                and x.table.lower() == alias
                                and y.table
                                and y.table.lower() != alias
                                and x.name.lower() in shape.keys
                            ):
                                return True
            return False

        def origins(expr):
            for col in expr.find_all(exp.Column):
                for alias, shape in sources.items():
                    if (
                        not col.table or alias == col.table.lower()
                    ) and col.name.lower() in shape.measures:
                        yield alias, shape

        def duplicated(alias, shape):
            return shape.expanded or any(
                a != alias and not unique(a, s) for a, s in sources.items()
            )

        for fn in stmt.find_all(exp.Sum, exp.Avg, exp.Count):
            if fn.find_ancestor(exp.Select) is not stmt:
                continue
            for alias, shape in origins(fn):
                if isinstance(fn.this, exp.Distinct) or duplicated(alias, shape):
                    raise error(
                        "订单金额或件数可能重复或被错误去重，请按 order_key 去重明细后关联，不要按金额 DISTINCT"
                    )
        measures = set()
        keys = set()
        expanded = False
        for col in stmt.expressions:
            key = col.alias_or_name.lower()
            for alias, shape in origins(col):
                measures.add(key)
                expanded |= duplicated(alias, shape)
            if col.is_star:
                if len(sources) == 1:
                    keys.update(next(iter(sources.values())).keys)
                for alias, shape in sources.items():
                    measures.update(shape.measures)
                    expanded |= bool(shape.measures and duplicated(alias, shape))
            base = col.unalias()
            if (
                len(sources) == 1
                and isinstance(base, exp.Column)
                and base.name.lower() in next(iter(sources.values())).keys
            ):
                keys.add(key)
        group = stmt.args.get("group")
        if (
            group
            and len(group.expressions) == 1
            and isinstance(group.expressions[0], exp.Column)
        ):
            key = group.expressions[0].name.lower()
            keys.update(
                c.alias_or_name.lower()
                for c in stmt.expressions
                if isinstance(c.unalias(), exp.Column)
                and c.unalias().name.lower() == key
            )
        if (
            stmt.args.get("distinct")
            and len(stmt.expressions) == 1
            and isinstance(stmt.expressions[0].unalias(), exp.Column)
        ):
            keys.add(stmt.expressions[0].alias_or_name.lower())
        resolved[id(scope)] = Shape(measures, keys, expanded)
