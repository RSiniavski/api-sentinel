# API Sentinel — Architecture Decision Log

**Document status:** Active  
**Last updated:** 2026-10-30

This document records important product, architectural, and technical decisions made during API Sentinel development.

Decisions may be superseded when new information or implementation experience justifies a change.

---

## ADR-001 — Standalone Product

**Status:** Accepted  
**Date:** 2026-10-30

### Context

API Sentinel is intended to become an independent API testing and monitoring platform.

### Decision

Develop API Sentinel as a standalone product with its own architecture, repository, and development lifecycle.

### Consequences

- Independent product evolution.
- Independent deployment.
- No mandatory dependency on other applications.
- Freedom to select technologies specifically for API Sentinel.

---

## ADR-002 — Basic Edition Before AI Edition

**Status:** Accepted  
**Date:** 2026-10-30

### Context

AI-powered functionality can introduce additional complexity, infrastructure costs, and unpredictable behavior.

### Decision

Build and validate the deterministic Basic Edition before implementing AI capabilities.

### Consequences

- Earlier delivery of a useful product.
- Real-world user feedback before AI investment.
- Clear separation between deterministic testing and AI-assisted analysis.

---

## ADR-003 — OpenAPI as the Initial Source of Truth

**Status:** Accepted  
**Date:** 2026-10-30

### Context

OpenAPI specifications describe API endpoints, methods, parameters, schemas, authentication, and response contracts.

### Decision

Use OpenAPI specifications as the primary input for initial test discovery and generation.

### Consequences

- Automated endpoint discovery.
- Structured test generation.
- Contract-based validation.
- A foundation for future business-oriented testing.

OpenAPI alone does not guarantee complete business-logic coverage.

---

## ADR-004 — Structured Test Definitions

**Status:** Accepted  
**Date:** 2026-10-30

### Context

AI-generated or dynamically generated executable code introduces security and reliability risks.

### Decision

Represent generated tests as structured definitions interpreted by a controlled execution engine.

Do not execute arbitrary generated code directly.

### Consequences

- More predictable execution.
- Easier validation.
- Better security boundaries.
- Future AI integration without giving AI unrestricted execution capabilities.

---

## ADR-005 — Modular Architecture

**Status:** Accepted  
**Date:** 2026-10-30

### Context

The product is expected to evolve from basic OpenAPI testing into a broader quality platform.

### Decision

Separate parsing, test generation, test execution, persistence, frontend, and future AI responsibilities into distinct modules.

### Consequences

- Easier maintenance.
- Independent component evolution.
- Reduced coupling.
- Better extensibility.

---

## ADR-006 — Python and FastAPI

**Status:** Proposed

### Context

The backend requires a maintainable framework with support for asynchronous operations and API development.

### Decision

Use Python with FastAPI as the proposed backend technology.

### Consequences

- Python ecosystem integration.
- Automatic API documentation.
- Structured request validation.
- Suitable foundation for modular backend development.

Final dependency compatibility must be validated before production use.

---

## ADR-007 — Python 3.15.2 for Initial Development

**Status:** Accepted for local development; production suitability pending validation  
**Date:** 2026-10-30

### Context

Python 3.15.2 is installed on the primary development machine.

### Decision

Use Python 3.15.2 in the initial local development environment.

### Consequences

- New language runtime features are available.
- All dependencies must be checked for compatibility.
- Production runtime selection remains subject to integration testing.

---

## ADR-008 — Isolated Python Environment

**Status:** Accepted  
**Date:** 2026-10-30

### Context

Global Python packages can cause conflicts between projects.

### Decision

Use a project-specific virtual environment named `.venv`.

### Consequences

- Isolated dependencies.
- Reproducible project setup.
- No global dependency pollution.
- `.venv` must remain excluded from Git.

---

## ADR-009 — PostgreSQL as Proposed Database

**Status:** Proposed

### Context

The platform will need persistent storage for users, projects, specifications, test definitions, execution records, and results.

### Decision

Use PostgreSQL as the proposed primary database.

### Consequences

- Relational data model.
- Transaction support.
- Suitable foundation for future multi-user functionality.

The ORM, driver, and migration strategy remain open.

---

## ADR-010 — GitHub Repository

**Status:** Accepted  
**Date:** 2026-10-30

### Context

The project needs source control and a central repository.

### Decision

Host the project in a GitHub repository.

Repository:

https://github.com/RSiniavski/api-sentinel

### Consequences

- Version history.
- Remote backup.
- Future collaboration.
- Potential CI integration.

---

## ADR-011 — Documentation-Driven Development

**Status:** Accepted  
**Date:** 2026-10-30

### Context

The project includes multiple architectural components and a multi-stage development plan.

### Decision

Maintain product, architecture, technical, and development documentation inside the repository.

Update documentation when significant requirements or implementation decisions change.

### Consequences

- Shared source of truth.
- Better continuity.
- Easier onboarding.
- Traceability of technical decisions.

---

## ADR-012 — Dependency Compatibility Before Runtime Commitment

**Status:** Accepted  
**Date:** 2026-10-30

### Context

The newest Python version is not necessarily supported by every third-party package.

### Decision

Validate the complete dependency stack before committing to a production Python runtime.

### Consequences

- Reduced compatibility risk.
- Evidence-based runtime selection.
- Freedom to choose a different runtime if a critical dependency requires it.

---

## ADR-013 — Execution Target Access Model and DNS Pinning

**Status:** Accepted

**Date:** 2026-12-16

### Context

The Test Execution Engine sends requests to APIs chosen by the user. Many legitimate targets are not public: a local development server, a service on a private network, an API inside a cloud VPC, or an API reachable only through a VPN. A hostname can also resolve to a different address at connection time than at an earlier lookup (DNS rebinding).

### Decision

1. **Supported targets.** Basic Edition supports local, private and public API targets, including loopback, local-network, VPC, VPN and public addresses. There is no public-IP-only restriction. There is no mandatory target registry, IP allowlist, approval workflow or Local/Hosted target classification.
2. **Authorization responsibility.** API Sentinel is a testing tool. The user is responsible for being authorized to test the target they select. This records who is responsible; it is not a technical control and does not guarantee that a target is safe or authorized.
3. **Address handling.** The executor does not refuse loopback, private, link-local, VPN-like or public addresses. No address-range or destination policy is implemented.
4. **DNS pinning for direct connections.** For a new direct connection the transport resolves the target hostname once and connects to the resolved addresses, in the order the resolver returned them, trying the next one if a connect fails. It does not resolve the name again for that connection. The request URL is not changed, so the original hostname is still used for the HTTP `Host` header, TLS SNI and certificate hostname verification. DNS pinning provides connection consistency and reproducibility. It is not an address filter and not an authorization check. It applies per connection: each prepared case is sent with its own client, so a later case resolves the name again.
5. **Proxy limitation.** Direct connections use the DNS-pinned transport. When an HTTP proxy is configured (`ExecutionConfig.proxy_url`), the proxy resolves the target hostname itself, so target DNS pinning does not apply to the proxy-mediated target connection. The connection to the proxy host is not pinned either. A proxy connection does not have the DNS guarantees of a direct connection.
6. **Exposure gate.** Execution is currently a library operation (`execute_suite`); no API route or UI calls it. Before execution is exposed through an API or UI, and in particular to untrusted users, authorization and SSRF protections must be assessed and decided. SSRF protection and target authorization are not implemented.
7. **Request methods.** Requests are sent as prepared for every HTTP method (including POST, PUT, PATCH and DELETE). No confirmation or blocking of destructive operations is implemented.

### Consequences

- Local, private and VPN-only APIs can be tested.
- A machine that runs API Sentinel can be pointed at anything it can reach. Running it as a shared or hosted service therefore needs the assessment in point 6 first.
- DNS rebinding and SSRF stay documented risks (see `ARCHITECTURE.md` §6). The pinned transport makes a connection use the address from its own lookup, which any future destination policy would need, but it enforces no policy itself.
- Proxy-mediated traffic is outside the DNS guarantee of point 4.
- The security status of each control is kept in `ARCHITECTURE.md` §6; implementation details are in `AGENTS.md` §12.

---

**Maintenance rule:** New significant architectural or technical decisions should be added as new ADR entries. Existing accepted decisions should not be silently rewritten; superseded decisions must retain their history.