"""Resolved serialization metadata for the effective parameters of one endpoint.

The resolver reads the effective parameter list that the Normalizer already built
(path-level and operation-level declarations, merged and overridden), follows local
parameter references through the supplied API Model, applies the OpenAPI defaults
for `style`, `explode` and `allowReserved`, and separates the parameters it can
describe from those it cannot. It performs no request preparation and no encoding.

Only direct primitive parameter schemas are supported, like the test generator. A
parameter that cannot be described is never returned as resolved metadata: a required
one raises ParameterResolutionError, because every generated case of the endpoint
contains it, and an optional one is listed in `unsupported`, so that the rest of the
endpoint stays usable.

The test generator omits an optional parameter whose schema it cannot generate (an
array, an object, `content`), but it does not validate `style`, `explode` or
`allowReserved`. It can therefore put an optional primitive parameter with an
unsupported serialization, such as `style: deepObject`, into a generated case, and an
`UnsupportedParameter` entry does not mean that no case contains the parameter.

Contract for the request preparation: it must inspect every parameter present in a
GeneratedTestCase and look it up with `EndpointParameterSerialization.find`. If the
entry is an `UnsupportedParameter`, or there is none, the preparation must fail
explicitly with that entry's `code` and `message` and must not send the HTTP request.
It must never drop the parameter and send the rest.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import unquote

from app.services.openapi.models import (
    ApiModel,
    Endpoint,
    Model,
    Parameter,
    ParameterLocation,
    ParameterReference,
)

ParameterStyle = Literal["simple", "label", "matrix", "form"]
ParameterIssueCode = Literal[
    "parameter_content_unsupported",
    "parameter_schema_unsupported",
    "parameter_style_invalid",
    "parameter_style_schema_incompatible",
    "parameter_allow_reserved_not_applicable",
]

# The styles OpenAPI allows for each location (the first is the default), and the
# ones that apply to a primitive value. The others describe arrays and objects.
_STYLES_BY_LOCATION: dict[str, tuple[str, ...]] = {
    "path": ("simple", "label", "matrix"),
    "query": ("form", "spaceDelimited", "pipeDelimited", "deepObject"),
    "header": ("simple",),
    "cookie": ("form",),
}
_PRIMITIVE_STYLES: dict[str, tuple[ParameterStyle, ...]] = {
    "path": ("simple", "label", "matrix"),
    "query": ("form",),
    "header": ("simple",),
    "cookie": ("form",),
}
_PARAMETER_REFERENCE_PREFIX = "#/components/parameters/"
_SCHEMA_REFERENCE_PREFIX = "#/components/schemas/"
_SCHEMA_REFERENCE_ANNOTATIONS = frozenset({"description", "title", "summary"})
_PRIMITIVE_TYPES = frozenset({"string", "integer", "number", "boolean", "null"})
_JSON_TYPES = _PRIMITIVE_TYPES | {"object", "array"}


class ParameterResolutionError(Exception):
    """Raised when the effective parameters of an endpoint cannot be resolved.

    `code` is a stable identifier. The reference and identity codes are
    parameter_reference_unsupported, parameter_reference_unresolved,
    parameter_reference_cycle and parameter_duplicate. A required parameter that
    cannot be described raises one of the ParameterIssueCode values.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ResolvedParameter(Model):
    """The serialization metadata of one supported effective parameter.

    `name` keeps the spelling of the effective declaration. Use `key` to compare
    identities: header names are case-insensitive, all other names are exact.
    """

    name: str
    location: ParameterLocation
    style: ParameterStyle
    explode: bool
    allow_reserved: bool

    @property
    def key(self) -> tuple[ParameterLocation, str]:
        return parameter_key(self.location, self.name)


class UnsupportedParameter(Model):
    """An optional effective parameter that has no serialization metadata, and why.

    A generated case may still contain such a parameter: the test generator omits an
    optional parameter with an unsupported schema or `content`, but it does not validate
    `style`, `explode` or `allowReserved`, so it can include a primitive parameter whose
    serialization is unsupported here. When a case holds a parameter whose entry is an
    UnsupportedParameter, the request preparation must fail explicitly with `code` and
    `message`, must not omit the parameter, and must not send the request.
    """

    name: str
    location: ParameterLocation
    code: ParameterIssueCode
    message: str

    @property
    def key(self) -> tuple[ParameterLocation, str]:
        return parameter_key(self.location, self.name)


class EndpointParameterSerialization(Model):
    """The effective parameters of one endpoint, in declaration order, split by support.

    `path` and `method` are the identity of the endpoint the metadata was resolved for,
    copied unchanged from the Endpoint: `path` is the path template and `method` the
    normalized (lowercase) method. A consumer that also holds a GeneratedTestCase must
    compare them with the case's `path` and `method` before using the metadata. They
    identify the endpoint only, not the API document it came from. Both are required.
    """

    path: str
    method: str
    parameters: tuple[ResolvedParameter, ...] = ()
    unsupported: tuple[UnsupportedParameter, ...] = ()

    def find(self, location: ParameterLocation, name: str) -> ResolvedParameter | UnsupportedParameter | None:
        """The entry with this identity (header names compared case-insensitively), if any."""
        key = parameter_key(location, name)
        for entry in (*self.parameters, *self.unsupported):
            if entry.key == key:
                return entry
        return None


def parameter_key(location: ParameterLocation, name: str) -> tuple[ParameterLocation, str]:
    """The logical identity of a parameter: its location and its normalized name."""
    return location, name.lower() if location == "header" else name


def resolve_parameter_serialization(api: ApiModel, endpoint: Endpoint) -> EndpointParameterSerialization:
    """Resolve the serialization metadata of every effective parameter of `endpoint`.

    Both tuples of the result follow the order of `endpoint.parameters`. Nothing is
    mutated. The result carries the endpoint's `path` and `method` unchanged. A
    reference that cannot be followed, or an identity declared twice, raises
    ParameterResolutionError, because the effective list is then not well defined. A
    required parameter that cannot be described raises it too; an optional one is listed
    in `unsupported`. An explicit value is never replaced by a default.
    """
    context = f"{endpoint.method.upper()} {endpoint.path}"
    supported: list[ResolvedParameter] = []
    unsupported: list[UnsupportedParameter] = []
    seen: set[tuple[ParameterLocation, str]] = set()
    for entry in endpoint.parameters:
        parameter = _declaration(entry, api, context)
        key = parameter_key(parameter.location, parameter.name)
        if key in seen:
            raise ParameterResolutionError(
                "parameter_duplicate",
                f"Parameter '{parameter.name}' in {parameter.location} is declared twice at {context}.",
            )
        seen.add(key)
        issue = _issue(parameter, api, f"parameter '{parameter.name}' in {parameter.location} at {context}")
        if issue is None:
            supported.append(_resolved(parameter))
        elif parameter.required:
            raise ParameterResolutionError(*issue)
        else:
            unsupported.append(
                UnsupportedParameter(name=parameter.name, location=parameter.location, code=issue[0], message=issue[1])
            )
    return EndpointParameterSerialization(
        path=endpoint.path,
        method=endpoint.method,
        parameters=tuple(supported),
        unsupported=tuple(unsupported),
    )


def _declaration(entry: Parameter | ParameterReference, api: ApiModel, context: str) -> Parameter:
    """Follow local `#/components/parameters/<name>` references to a Parameter.

    Parsed in the order of the test generator's `_resolve_parameter`: a repeated URI is a
    cycle; the raw URI must start with `#/components/parameters/` and leave a non-empty
    segment without `/`; only then is the segment percent-decoded and `~1`, `~0` unescaped.
    So a percent-encoded slash (`%2F`) is part of the component name, not a path separator.
    """
    followed: set[str] = set()
    current = entry
    while isinstance(current, ParameterReference):
        uri = current.reference.uri
        if uri in followed:
            raise ParameterResolutionError(
                "parameter_reference_cycle", f"Cyclic parameter reference chain through '{uri}' at {context}."
            )
        followed.add(uri)
        segment = uri[len(_PARAMETER_REFERENCE_PREFIX) :]
        if not uri.startswith(_PARAMETER_REFERENCE_PREFIX) or not segment or "/" in segment:
            raise ParameterResolutionError(
                "parameter_reference_unsupported",
                f"Only #/components/parameters/<name> references are supported; got '{uri}' at {context}.",
            )
        name = unquote(segment).replace("~1", "/").replace("~0", "~")
        target = api.components.parameters.get(name)
        if target is None:
            raise ParameterResolutionError(
                "parameter_reference_unresolved", f"Parameter reference '{uri}' has no component target at {context}."
            )
        current = target
    return current


def _issue(parameter: Parameter, api: ApiModel, where: str) -> tuple[ParameterIssueCode, str] | None:
    """Why this declaration has no serialization metadata, or None when it is supported."""
    if parameter.content is not None:
        return "parameter_content_unsupported", f"The {where} uses `content`, which has no style-based serialization."
    schema_problem = _schema_problem(parameter, api)
    if schema_problem is not None:
        return "parameter_schema_unsupported", (
            f"The {where} needs a direct primitive schema; {schema_problem}. "
            "Array and object parameters are not supported."
        )
    location = parameter.location
    style = _STYLES_BY_LOCATION[location][0] if parameter.style is None else parameter.style
    if style not in _STYLES_BY_LOCATION[location]:
        return "parameter_style_invalid", (
            f"Style {style!r} is not valid for the {where}; expected one of: "
            f"{', '.join(_STYLES_BY_LOCATION[location])}."
        )
    if style not in _PRIMITIVE_STYLES[location]:
        return "parameter_style_schema_incompatible", (
            f"Style {style!r} serializes arrays or objects, but the schema of the {where} is primitive; "
            f"a primitive {location} parameter uses: {', '.join(_PRIMITIVE_STYLES[location])}."
        )
    if parameter.allow_reserved is True and location != "query":
        return "parameter_allow_reserved_not_applicable", (
            f"`allowReserved: true` applies to query parameters only, but the {where} sets it."
        )
    return None


def _resolved(parameter: Parameter) -> ResolvedParameter:
    style = _PRIMITIVE_STYLES[parameter.location][0] if parameter.style is None else parameter.style
    return ResolvedParameter(
        name=parameter.name,
        location=parameter.location,
        style=style,  # type: ignore[arg-type]  # checked by _issue
        explode=(style == "form") if parameter.explode is None else parameter.explode,
        allow_reserved=bool(parameter.allow_reserved),
    )


def _schema_problem(parameter: Parameter, api: ApiModel) -> str | None:
    """Why the parameter schema is not a direct primitive schema, or None.

    Mirrors the rule of the test generator: local `#/components/schemas/<name>` references
    (with annotation keywords only next to `$ref`) are followed, and the schema must
    declare primitive types only, with at most one non-null type. Keywords other than
    `type` and `$ref` are not inspected here.
    """
    if parameter.schema is None:
        return "it has no schema"
    raw: Any = parameter.schema.raw
    followed: list[str] = []
    while isinstance(raw, dict) and isinstance(raw.get("$ref"), str):
        uri = raw["$ref"]
        if uri in followed:
            return f"the schema reference '{uri}' is cyclic"
        followed.append(uri)
        if any(key != "$ref" and key not in _SCHEMA_REFERENCE_ANNOTATIONS and not key.startswith("x-") for key in raw):
            return f"the schema reference '{uri}' has keywords next to $ref"
        segment = uri[len(_SCHEMA_REFERENCE_PREFIX) :]
        if not uri.startswith(_SCHEMA_REFERENCE_PREFIX) or not segment or "/" in segment:
            return f"only #/components/schemas/<name> references are supported, got '{uri}'"
        target = api.components.schemas.get(unquote(segment).replace("~1", "/").replace("~0", "~"))
        if target is None:
            return f"the schema reference '{uri}' has no component target"
        raw = target.raw
    if not isinstance(raw, dict) or "type" not in raw:
        return "the schema declares no `type`"
    declared = raw["type"]
    if isinstance(declared, str):
        types: tuple[str, ...] = (declared,)
    elif isinstance(declared, list) and api.openapi_version.startswith("3.1.") and all(isinstance(t, str) for t in declared):
        types = tuple(declared)
    else:
        return "the schema `type` is not a supported declaration"
    if not types or any(t not in _JSON_TYPES for t in types):
        return "the schema `type` is not a JSON type"
    if any(t not in _PRIMITIVE_TYPES for t in types):
        return f"the schema type is {', '.join(types)}"
    if api.openapi_version.startswith("3.0.") and "null" in types:
        return "the null type is not supported by OpenAPI 3.0"
    if sum(t != "null" for t in types) > 1:
        return "only one non-null type is supported"
    return None
