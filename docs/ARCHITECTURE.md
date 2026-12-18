# API Sentinel — System Architecture

**Document status:** Initial proposal  
**Last updated:** 2026-10-30

## 1. Architectural Vision

API Sentinel will use a modular architecture with clearly separated responsibilities.

The system should support independent development and evolution of its main components while maintaining a consistent interface between them.

The initial architecture will prioritize simplicity, maintainability, security, and future extensibility.

## 2. High-Level Architecture

The proposed system consists of the following components:

1. Frontend — user interface.
2. Backend API — application logic and communication layer.
3. Specification Parser — OpenAPI specification processing.
4. Test Generator — automatic test generation.
5. Test Execution Engine — controlled test execution.
6. Database — persistent application and test data storage.
7. Background Worker — asynchronous and scheduled operations.
8. AI Engine — future component for intelligent analysis and scenario generation.

## 3. Component Responsibilities

### 3.1 Frontend

Responsible for user interaction.

Main responsibilities:

- User authentication and account management.
- API specification upload.
- API endpoint exploration.
- Environment configuration.
- Authentication configuration.
- Test suite management.
- Test execution control.
- Results visualization.
- Execution history.

Proposed technology: React + TypeScript.

### 3.2 Backend API

The central application layer.

Main responsibilities:

- User and project management.
- API specification management.
- Environment configuration.
- Authentication settings.
- Test suite management.
- Execution orchestration.
- Results management.
- Communication with background workers.

Proposed technology: Python + FastAPI.

### 3.3 Specification Parser

Responsible for reading and interpreting OpenAPI documents.

Main responsibilities:

- YAML and JSON parsing.
- OpenAPI version detection.
- Specification validation.
- Endpoint discovery.
- Parameter extraction.
- Request and response schema extraction.
- Authentication definition extraction.
- Reference resolution.

The parser should produce a normalized internal representation that can be consumed by other system components.

### 3.4 Test Generator

Responsible for generating test definitions from the normalized API specification.

Initial test categories:

- Positive tests.
- Negative tests.
- Boundary tests.
- Required-field validation.
- Data-type validation.
- Contract validation.

The generator should produce structured test definitions rather than arbitrary executable code.

### 3.5 Test Execution Engine

Responsible for executing generated tests.

Main responsibilities:

- HTTP request preparation.
- Authentication handling.
- Request execution.
- Response validation.
- Response time measurement.
- Result classification.
- Failure diagnostics.

The execution engine must operate with appropriate security and resource restrictions.

The target access model (supported targets, the user's authorization responsibility, DNS pinning for direct connections and the proxy limitation) is recorded in ADR-013. The status of each security control is listed in §6.

### 3.6 Database

Responsible for persistent storage.

Initial data categories:

- Users.
- Projects.
- API specifications.
- API environments.
- Authentication configurations.
- Test suites.
- Test definitions.
- Execution runs.
- Individual test results.

Proposed technology: PostgreSQL.

### 3.7 Background Worker

Responsible for operations that should not block normal API requests.

Potential responsibilities:

- Long-running test execution.
- Scheduled test runs.
- Report generation.
- Future monitoring tasks.

The background processing technology will be selected after evaluating actual MVP requirements.

### 3.8 AI Engine — Future Component

The AI Engine will be introduced in a later development stage.

Its responsibilities may include:

- Business requirements analysis.
- Business-rule extraction.
- Business-oriented test generation.
- Multi-step workflow suggestions.
- Failure analysis.
- Test coverage recommendations.

AI-generated definitions must pass validation before reaching the execution engine.

The AI Engine must not execute arbitrary generated code.

## 4. Main Data Flow

Initial API testing workflow:

1. User uploads an OpenAPI specification.
2. Backend receives and stores the specification.
3. Specification Parser validates and processes it.
4. Parser produces a normalized API representation.
5. Test Generator creates structured test definitions.
6. User reviews the generated tests.
7. User starts a test execution.
8. Backend schedules or initiates execution.
9. Test Execution Engine sends requests to the target API.
10. Responses are validated.
11. Execution results are stored in the database.
12. Frontend displays the results.

## 5. Architectural Boundaries

The following responsibilities must remain separated:

- Parsing must not execute API requests.
- Test generation must not directly execute tests.
- Execution must not depend on frontend implementation.
- AI must not bypass validation and execution controls.
- Authentication secrets must not be exposed in logs or reports.

## 6. Security Architecture

Security requirements apply across all components.

Initial considerations:

- Secure credential storage.
- Protection against SSRF.
- Handling of target API addresses (Basic Edition applies no address-range restriction; see ADR-013).
- Execution timeouts and resource limits.
- Isolation of test execution.
- Input validation.
- Authorization checks.
- Secret redaction in logs.
- Protection against accidental destructive operations.

### 6.1 Status of execution-time controls

Documented considerations are not implemented controls. The status below was checked against `backend/app/services/http_execution/` for Phase 5.

Implemented:

- Timeouts for each request: connect, read, write and pool. There is no overall timeout for a request or a run.
- A response size limit, applied to the bytes while they are read (default 10 MiB).
- Connection pool limits, sequential execution, and a limit of 50,000 cases for one suite run.
- Fixed policies: no redirect following, no retries, no use of proxy or certificate environment variables, HTTP/1.1 only.
- TLS certificate verification, on by default. It can be turned off, or a custom CA bundle can be set, in `ExecutionConfig`.
- Failure results hold a fixed message and the exception class name only, never a URL, header, body or exception text.
- DNS pinning for direct connections (ADR-013). It provides connection consistency. It does not filter addresses and does not authorize anything.
- Authentication (ADR-014): API key (header, query, cookie), HTTP Bearer and HTTP Basic, resolved from the effective security of each case. Credentials are supplied per run, are not part of the config, the generated models or the results, and are held in memory only. A non-secret record of what was applied is kept in the result.

Not implemented:

- SSRF protection and any destination (address-range) policy.
- Target authorization of any kind. The user is responsible (ADR-013).
- Confirmation or blocking of destructive HTTP methods.
- Credential storage (credentials exist in memory for one run only).
- Authentication for OAuth2, OpenID Connect, mutualTLS and other HTTP schemes: these are reported as unsupported and never sent unauthenticated (unless an anonymous alternative is declared).
- Run-level controls: overall timeout, cancellation, rate limiting and concurrency control.
- Isolation of test execution.
- DNS pinning of proxy-mediated connections: the proxy resolves the target host itself.

By decision, Basic Edition will not add a public-IP-only restriction, a mandatory target registry, an IP allowlist, an approval workflow or a Local/Hosted target classification (ADR-013).

Documented risks that remain:

- SSRF: the machine that runs the engine can send requests to any host it can reach, including internal services and link-local metadata addresses.
- DNS rebinding: a name can resolve differently at different times. The pinned transport removes this gap inside one direct connection only. A proxy resolves the target itself.
- Misuse against a target the user is not authorized to test.
- Credentials: a server may echo a credential in a response, and stored responses are not scrubbed. Credentials sent over plain HTTP, through a proxy or with TLS verification off can be read on the wire (ADR-014).

Any future API or UI exposure of execution must be assessed for authorization and SSRF protections before it is open to untrusted users.

## 7. Extensibility

The architecture should support future additions without requiring major changes to the core application.

Potential extensions:

- AI-powered test generation.
- API monitoring.
- Webhook-triggered execution.
- Additional authentication methods.
- Custom validation plugins.
- Additional test generation strategies.
- Team collaboration.
- External integrations.

## 8. Architecture Evolution

This document describes the initial proposed architecture.

Implementation decisions may change as the product evolves.

Significant architectural changes must be recorded in `DECISIONS.md`.

---

**Document status:** Initial proposal  
**Last updated:** 2026-10-30