# Backend Python Code Style

This guide applies to new and modified Python code in `backend/`. The current
minimum runtime is Python 3.13, as declared in [pyproject.toml](pyproject.toml).

## Scope and File Layout

- Keep auxiliary constants, variables, and functions in the smallest practical
  scope. In a module built around one class, put helpers used only by that class
  inside it as private methods. Use an instance method when the helper needs
  instance state and `@staticmethod` when it needs neither instance nor class state.
- A helper used by just one function may be defined inside that function. This
  works particularly well when the helper uses parameters or local variables from
  its enclosing function. See `_convert_search_result` and
  `_optimize_search_response` in [web_search.py](agent/tools/web_search.py).
- Put module-level helpers with a leading underscore after imports and module
  constants, generally before the main classes or public functions. Follow actual
  dependencies when they dictate definition order.
- In [model_call.py](agent/graphs/model_call.py), `ModelCallGraph` keeps
  `_convert_tool_message` and `_record_reasoning_duration` as private static
  methods because they serve the graph and need no instance or class state.

## Packages and Public Interfaces

- Decide whether to write `__init__.py` at each directory level based on how
  that level is meant to organize the package. Add it for a regular package,
  a unified import entry point, or package initialization. A file that only marks
  a regular package may be empty. A grouping directory or an intentional namespace
  package may omit it.
- By default, end each Python module with an explicit `__all__ = [...]`
  listing the names it intends to expose. Omit it where it serves no purpose,
  such as a test module with no public interface or an empty package marker.
  An `__init__.py` that re-exports names follows the same rule.
- Expose shared functionality through public names. Place it in the module
  closest to its shared responsibility that its callers can all depend on.
  Unit tests may exercise private implementation details directly when needed.

## Typing and Data Modeling

- Use modern annotation syntax. Declare generic parameters directly on the class
  or function, as in `class Repository[T]` and
  `def first[T](items: list[T]) -> T`. Declare type aliases with `type`, as in
  `type Maybe[T] = T | None`. Use built-in collection types and union operators
  in annotations such as `list[str]`, `dict[str, int]`, and `str | int`.
- Annotate the parameters and return types of public functions, public methods,
  and private helpers that pass data across function boundaries. Use `-> None`
  when there is no return value. Ordinary local variables and simple local
  helpers may rely on inference.
- Use `@overload` when argument types or values determine the return type and
  that relationship can be expressed statically. Keep one implementation.
  [structured.py](agent/models/structured.py) illustrates this with
  `load_structured_model()`, which returns `StructuredModel[T]` for a model
  class `type[T]` and `StructuredModel[dict[str, Any]]` for a dictionary schema.
- Mark overrides of base-class methods with `@override` from `typing`.
  Methods that satisfy a `Protocol` through structural typing are checked
  against that protocol.
- Model structured data with known fields and field types as a class or
  `TypedDict`. Use `TypedDict` for dictionary-shaped data such as Agent state
  and Pydantic models when runtime validation is needed. For internal data
  objects, choose a dataclass or a regular class according to its role.
  Review uses of `Any`, `cast`, and type-check suppressions case by case.
- When an omitted field, explicit `None`, or a value such as `False`, `0`,
  or an empty collection has different semantics, check field presence or
  the relevant value explicitly. Model configuration updates use
  `model_fields_set` to distinguish omission from an explicit clear.

## Abstraction, Naming, and Exceptions

- Reuse existing types for the same domain concept. Extract a shared
  implementation once the callers are confirmed to follow the same business
  rule and should change together.
- Use `snake_case` for modules, functions, and variables, `PascalCase` for
  classes, and `UPPER_CASE` for constants. For new lookup APIs, use `find_*`
  when absence can return `None` and `require_*` when absence raises a domain
  exception. Existing `get_*` and framework APIs follow their own contracts.
- Prefer keyword-only parameters for easily confused values such as
  Boolean switches, multiple IDs, or same-typed inputs with different meanings.
  A clear primary parameter may remain positional.
- Raise domain-specific exceptions in business code and map them to HTTP status
  codes at the HTTP boundary. When translating an exception, preserve its cause
  with `raise ... from error`. Reserve broad exception handlers for boundaries
  that own recovery, rollback, or task cleanup.

## Comments and Formatting

- Use comments to explain reasons, compatibility constraints, and subtle
  behavior. Use docstrings for contracts callers need to know, such as
  preconditions, meaningful side effects, and exceptions. Comments and internal
  docstrings may use English or Chinese. Write OpenAPI metadata in English.
- Follow PEP 8 and the repository's [Ruff configuration](pyproject.toml).
  Use four-space indentation and double quotes. Ruff uses an 88-character
  formatting target and checks import ordering.

## Checks and Submission

Business Python code must pass Pyright at the `basic` level or higher.
Files under `backend/utils/` and `backend/tests/` are exempt from that
minimum and may still be checked when useful. From `backend/`, run the
following commands with the paths of the files being changed.

```sh
uv run --frozen pyright -p ../pyrightconfig.json services/context_compaction_settings_service.py
uv run --frozen ruff check services/context_compaction_settings_service.py
uv run --frozen ruff format --check services/context_compaction_settings_service.py
```

The current [Pyright configuration](../pyrightconfig.json) still includes
`utils/` and `tests/`. For a repository-wide check against this policy,
pass the paths of versioned Python files and omit those two directories.
Omit the file argument to inspect the full configured scope, which can
also include local files ignored by Git. At commit `51f05cb`, Pyright
reported 170 errors in that broader scope. Of the 34 errors outside
`utils/` and `tests/`, 29 came from versioned files and 5 came from
Git-ignored local scripts.

The [Backend Quality workflow](../.github/workflows/backend-quality.yml) runs
scoped Pyright, Ruff lint, and Ruff formatting checks on pull requests.
The backend test workflows run when changes land on `main`.
