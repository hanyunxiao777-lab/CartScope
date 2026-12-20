"""Per-run copy-on-write tables. The planner sees schemas and counts only."""

from pydantic import BaseModel, ConfigDict, Field
from ..datasets.recipe import RecipeError, Transform, transform
from ..datasets.tables import describe


class TransformFrame(BaseModel):
    """按字段名组合配方，激活新版本。base省略沿用当前，0原始，空steps切回指定版本。source=0主表，1至4辅表。join以主表x匹配source的唯一非空y，可先在辅表聚合。pivot以x为行、y为列、pivot_value为度量、reducer聚合、out为前缀。group_share/group_delta以[x,*by]联合分组计算y占比或距均值差。算术x op y写入out。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    base: int | None = Field(None, ge=0)
    steps: list[Transform] = Field(default_factory=list, max_length=8)
    purpose: str = Field(min_length=1, max_length=120)


def selection(frame, roles):
    from ..analysis.discovery import PRIVATE, SENSITIVE

    selected = {}
    for i, (name, role) in enumerate(zip(frame.columns, roles)):
        if role in ("忽略", "空列") or PRIVATE.search(name):
            continue
        if SENSITIVE.search(name):
            if role != "标识":
                continue
            alias = f"key_{i}_id"
            while alias in frame:
                alias = "_" + alias
            selected[name] = alias
        else:
            selected[name] = name
    return selected


def clean(frame, roles):
    selected = selection(frame, roles)
    return frame[list(selected)].rename(columns=selected)


def schema(frame):
    return [
        dict(
            name=c, distinct=int(frame[c].nunique()), missing=int(frame[c].isna().sum())
        )
        for c in frame
    ]


def describe_sources(frames):
    return [
        dict(source=i, rows=len(df), fields=schema(df)) for i, df in enumerate(frames)
    ]


class FrameLab:
    def __init__(self, work):
        self.original = (work.df, work.roles, work.preparation)
        self.frames = {0: [clean(work.df, work.roles), *work.aux]}
        self.views = {0: self.original}
        self.current = 0
        self.logs = {}
        self.memo = {}
        self.cost = 0

    def apply(self, work, action, restore_id=None):
        from ..analysis.discovery import PRIVATE, SENSITIVE

        parent = self.current if action.base is None else action.base
        if parent not in self.frames:
            raise ValueError("请选择已存在的 base 版本")
        tables = self.frames[parent].copy()
        lineage = self.logs.get(parent, {}).get("steps", [])
        if len(lineage) + len(action.steps) > 24:
            raise ValueError("单个分支最多24步")
        key = (parent, tuple(s.model_dump_json() for s in action.steps))
        version = self.memo.get(
            key, parent if not action.steps else max(self.frames) + 1
        )
        if restore_id is not None:
            version = restore_id
        fresh = version not in self.frames
        changes = []
        if fresh:
            for i, s in enumerate(action.steps, 1):
                if PRIVATE.search(s.out) or SENSITIVE.search(s.out):
                    raise ValueError("请使用普通派生列名")
                if s.op != "join" and any(
                    SENSITIVE.search(n) for n in (s.x, *s.by, s.y, s.pivot_value, s.order)
                ):
                    if not (
                        s.op in ("sum", "mean", "count", "distinct")
                        and not SENSITIVE.search(s.y)
                    ):
                        raise ValueError("标识仅作为关联键或汇总键")
                try:
                    changes.append(transform(tables, s))
                except (
                    TypeError,
                    KeyError,
                    IndexError,
                    OverflowError,
                    ValueError,
                ) as exc:
                    msg = str(exc) if isinstance(exc, RecipeError) else "请核对字段与类型"
                    raise ValueError(f"第{i}步 {s.op}：{msg}") from None
            cost = sum(
                t.size for t, old in zip(tables, self.frames[parent]) if t is not old
            )
            if cost + self.cost > 3000000:
                raise ValueError("中间表超出本轮300万单元格预算，请复用旧版本")
        else:
            tables = self.frames[version]
        if fresh:
            df = tables[0].astype("string")
            roles = [describe(c, df[c])["role"] for c in df]
            for i in self.original[2].get("categorical", []):
                name = work.raw.columns[i]
                if name in df:
                    roles[df.columns.get_loc(name)] = "类别"
            for i in (work.req.group, work.req.target, work.req.split_field):
                if i >= 0 and (
                    i >= len(df.columns)
                    or i >= len(work.df.columns)
                    or df.columns[i]
                    != selection(work.df, work.roles).get(work.df.columns[i])
                ):
                    raise ValueError("变换会改变已锁定字段编号，请保留原列或切回版本0")
            prep = {**self.original[2], "frame": version}
        else:
            df, roles, prep = self.views[version]
            for i in (work.req.group, work.req.target, work.req.split_field):
                if i >= 0 and (
                    i >= len(df.columns)
                    or i >= len(work.df.columns)
                    or selection(df, roles).get(df.columns[i])
                    != selection(work.df, work.roles).get(work.df.columns[i])
                ):
                    raise ValueError("切换版本会改变已锁定字段，请重新指定原表")
        if fresh:
            self.views[version] = (df, roles, prep)
            self.frames[version] = tables
            self.cost += cost
            self.memo[key] = version
            self.logs[version] = dict(
                parent=parent,
                purpose=action.purpose,
                steps=lineage
                + [s.model_dump(exclude_defaults=True) for s in action.steps],
                audit=changes,
            )
        self.current = version
        work.df, work.roles, work.preparation = df, roles, prep
        work.prepared = None
        return dict(
            version=version,
            reused=not fresh,
            available=list(self.frames),
            fields=[
                dict(i=i, name=work.safe_name(c), role=roles[i])
                for i, c in enumerate(df)
                if roles[i] != "忽略"
            ],
            sources=describe_sources(tables),
            changes=[
                {
                    k: v
                    for k, v in row.items()
                    if k not in ("columns", "pivot_labels", "left_keys", "right_keys")
                }
                for row in changes
            ],
        )


def restore(work, logs, version, prep):
    """Reconstruct the selected ancestry only; never trust client-supplied steps."""
    from ..tools.table_tools import PrepareDataset

    if prep:
        work.execute(PrepareDataset.model_validate(prep))
    lab = FrameLab(work)
    chain = []
    while version:
        entry = logs.get(str(version))
        if not entry or version in chain or entry["parent"] >= version:
            raise ValueError("中间表版本链无效")
        chain.append(version)
        version = entry["parent"]
    start = 0
    for v in reversed(chain):
        entry = logs[str(v)]
        action = TransformFrame(purpose=entry["purpose"], steps=entry["steps"][start:])
        lab.apply(work, action, restore_id=v)
        start = len(entry["steps"])
    work.lab = lab
    work.trace.append(dict(tool="RestoreFrame", frame=lab.current, reused=True, step=0))
