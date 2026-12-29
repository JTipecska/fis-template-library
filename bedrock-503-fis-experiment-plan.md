# bedrock-gateway-fault-injection — direct client-path and gateway fault-injection experiment plan

Goal: give Mark a game-day harness that validates a Bedrock fallback path on the unchanged client route and, separately, provides deterministic HTTP 503, 429, and 529 injection for retry and error-handling tests. The experiment must measure fallback coverage, failover time, error rate, and TTFT where applicable, while keeping the proxy mode clearly separate from direct client-path impairment.

Scope decision (2026-10-22): support `GatewayType=agentcore` and `GatewayType=litellm` with `WorkloadRuntime=ecs`, `ec2`, `eks`, or `lambda` documented separately. The normal production path for every type is direct gateway-to-Bedrock integration. The reusable direct client-path templates currently target ECS because the FIS task network actions have ECS-specific prerequisites. Direct SDK-to-Bedrock DNS or endpoint interception remains out of scope.

## Fault modes

### Direct client-path impairment

Use this mode first when the question is whether the unchanged production route detects a Bedrock impairment and switches to its fallback:

```text
Application or LiteLLM -> existing gateway/client path -> Bedrock Runtime
                                      ^
                                      FIS impairs client-task egress
```

The included `bedrock-gateway-fault-injection-ecs-client-path-latency-template.json` targets one running ECS task tagged `FIS-Ready=True` and uses `aws:ecs:task-network-latency` with `bedrock-runtime.<YOUR REGION>.amazonaws.com` as the source. The task must use `pidMode: task`, a network mode other than `bridge`, and Systems Manager management. The action affects IPv4 traffic only. A packet-loss variant can use `aws:ecs:task-network-packet-loss`; a port blackhole is broader because it can affect other HTTPS destinations.

This mode does not change AgentCore, LiteLLM, the application URL, or the gateway's Bedrock target. For EC2, EKS, and Lambda clients, use the platform's supported FIS action or an application-level fault flag. The ECS template does not claim to cover those runtimes.

### Proxy response injection

Use proxy-response mode when deterministic HTTP errors are needed for retry, fallback, and error-translation tests. The gateway owner changes the provider/upstream endpoint from Bedrock to the proxy for the experiment window; the proxy implements the same request contract and forwards no-fault traffic to real Bedrock.

FIS does not directly modify AgentCore, LiteLLM, EC2, ECS, or EKS configuration and does not provide a native Bedrock fault action. In proxy-response mode, FIS starts and stops SSM Automation, enforces the CloudWatch stop condition, and guarantees that the proxy's fault controls are disabled on completion or rollback.

## Gateway and runtime setup matrix

| GatewayType | WorkloadRuntime | Normal production path | Direct client-path fault mechanism | Proxy-response setup |
|---|---|---|---|---|
| `agentcore` | `ecs` | ECS application -> AgentCore -> Bedrock | ECS task network latency or packet loss | Temporary AgentCore provider target substitution |
| `agentcore` | `lambda` | Lambda -> AgentCore -> Bedrock | Lambda invocation delay or application fault flag | Temporary AgentCore provider target substitution |
| `litellm` | `ecs` | LiteLLM ECS -> Bedrock | ECS task network latency or packet loss | Temporary LiteLLM upstream substitution |
| `litellm` | `ec2` | LiteLLM EC2 -> Bedrock | Application fault flag or runtime-specific mechanism | Temporary LiteLLM upstream substitution |
| `litellm` | `eks` | LiteLLM EKS -> Bedrock | Application fault flag or runtime-specific mechanism | Temporary LiteLLM upstream substitution |

`GatewayType` identifies the gateway contract. `WorkloadRuntime` identifies the client workload that FIS can impair. FIS does not modify gateway configuration in direct client-path mode. In proxy-response mode, the gateway owner performs the temporary endpoint change and rollback.

## LiteLLM connection and minimal proxy insertion

LiteLLM's direct Bedrock provider uses boto3 and the LiteLLM workload identity. The direct deployment uses `bedrock/<model-id>` or `bedrock/converse/<model-id>`. The fault lane does not try to intercept that boto3 client. Instead, the same LiteLLM model alias is temporarily configured as an OpenAI-compatible deployment:

```yaml
model_list:
  - model_name: bedrock-test
    litellm_params:
      model: openai/<BEDROCK_MODEL_ID>
      api_base: https://<PROXY HTTPS ENDPOINT>/v1
      api_key: os.environ/FAULT_PROXY_API_KEY
```

LiteLLM then sends `POST /v1/chat/completions` to the proxy. The proxy validates the bearer key, applies the SSM rule, and signs a separate Bedrock request with its own workload identity for non-faulted calls. The application URL and model alias do not change. EC2, ECS, and EKS use the same LiteLLM configuration; only network reachability, secret delivery, and the direct-lane workload identity differ. The portable configs and smoke client are in `bedrock-gateway-fault-injection/litellm-test/`.

The LiteLLM workload keeps its existing Bedrock permission for direct rollback. It does not need a new Bedrock permission solely for the proxy lane. The proxy workload needs the SSM read and scoped Bedrock invoke permissions.

## Why the egress proxy is required

The application should not change its Gateway URL or request contract. The controlled change is the Gateway's provider/upstream target for the experiment window. For AgentCore, the direct inference-provider endpoint changes to the proxy. For LiteLLM, the model deployment temporarily changes from `bedrock/...` to `openai/<model-id>` with `api_base=https://<proxy>/v1` and a proxy bearer key. The proxy either injects a fault or creates a fresh task-role-authenticated Bedrock request. API Gateway, VPC Link, and a private ALB are optional edge controls only; they are not part of the core flow.

FIS does not directly modify AgentCore or provide a native Bedrock fault action. Its role is orchestration: start and stop SSM Automation, enforce the CloudWatch stop condition, and guarantee that the proxy's fault controls are disabled on completion or rollback.

## Which errors, and why
Per the official Bedrock reactive wording (Harbinger, 2026-10-03), the transient errors a resilient
caller is told to retry are **HTTP 503 and 529**, with backoff+jitter and an attempt cap; 429
`ThrottlingException` is the capacity/quota signal. The injector emits:
- `ServiceUnavailableException` — HTTP 503 (primary ask)
- HTTP 529 — "overloaded" transient signal called out alongside 503
- `ThrottlingException` — HTTP 429 (quota/capacity pressure, the CRIS pinning failure mode)
- optional: `LatencyMs` pre-error delay, to exercise timeouts / cooling-off

## Architecture (as designed)

Direct client-path mode:

```text
Application or LiteLLM -> existing gateway/client path -> Bedrock Runtime -> model
                                      ^
                                      FIS latency or packet-loss action on ECS client egress
```

Proxy response mode:

```text
Normal production:
Application -> gateway -> direct Bedrock integration -> model

Experiment window:
Application -> same gateway -> HTTPS proxy -> Bedrock Runtime -> model

FIS -> SSM Automation -> SSM Parameter Store
       /bedrock-fis/{InjectorId}/*
```

- ECS/Fargate is the reference AWS runtime for the proxy and the reusable direct client-path template.
- AgentCore uses a direct inference provider target whose endpoint is temporarily changed only in proxy-response mode.
- LiteLLM changes the model deployment's upstream or `api_base` only in proxy-response mode.
- The proxy creates a new SigV4 Bedrock request; it never forwards the gateway's inbound signature.
- The proxy fails open to real Bedrock when inactive or when SSM is unavailable.
- Faulted responses carry `x-fault-injected`, `x-fault-model`, `x-fault-matched-pattern`, and `x-fault-execution-id`.
- API Gateway IAM, VPC Link, and private ALB are optional edge hardening, not required by either the direct ECS client-path template or the core proxy contract.

## Wiring per gateway (no application change)

- **AgentCore Gateway:** direct production target -> Bedrock. During the experiment, set the provider target endpoint to the proxy HTTPS endpoint. Configure `GET /v1/models` and the same inference operation paths as the direct provider target.
- **LiteLLM on EC2:** change the model deployment's `api_base` or upstream URL to the proxy. Keep the proxy reachable from the EC2 instance and use the existing approved service-to-service authentication.
- **LiteLLM on ECS:** change the model deployment's `api_base` or upstream URL to the proxy. Use the ECS service network and task identity already approved for the deployment.
- **LiteLLM on EKS:** change the model deployment's `api_base` or upstream URL to the proxy. Use the cluster's approved service-to-service authentication and network policy.

## Files (as designed)
```
bedrock-gateway-fault-injection/
  README.md                                                     # gold-standard structure; authenticated AgentCore and LiteLLM wiring
  bedrock-gateway-fault-injection-architecture.md              # authenticated request-path architecture
  bedrock-gateway-fault-injection-security-design.md            # trust boundaries and security controls
  AWSFIS.json
  bedrock-gateway-fault-injection-experiment-template.json      # proxy-response FIS: start SSM automation + CW stop condition
  bedrock-gateway-fault-injection-ecs-client-path-latency-template.json # direct ECS client-path latency FIS template
  bedrock-gateway-fault-injection-ecs-client-path-packet-loss-template.json # direct ECS client-path packet-loss FIS template
  bedrock-gateway-fault-injection-automation.yaml               # SSM doc: enable -> hold -> disable, with rollback
  bedrock-gateway-fault-injection-fis-role-iam-policy.json      # proxy-response FIS/SSM permissions
  bedrock-gateway-fault-injection-ecs-client-path-fis-role-iam-policy.json # direct ECS FIS permissions
  bedrock-gateway-fault-injection-ssm-automation-role-iam-policy.json
  bedrock-gateway-fault-injection-injector-task-role-iam-policy.json
  bedrock-gateway-fault-injection-agentcore-gateway-role-iam-policy.json
  fis-iam-trust-relationship.json
  fallback-test-contract.example.json                            # model, Region, quota, retry, and success contract
  preflight.py                                                    # offline contract validation and AWS read-only checks
  agentic-failover-game-day-runbook.md                            # agentic baseline/fault/fallback/failback runbook
  agentic-client/
    app.py                                                        # agentic primary/fallback client with tool-call verification
    Dockerfile                                                    # non-root test workload image
    requirements.txt                                              # pinned workload dependencies
    gateway_messages.py                                           # Converse <-> Anthropic Messages translation for the Bedrock Gateway route
    test_gateway_messages.py                                      # unit tests for the gateway route translation and refusal detection
    task-role-policy.json                                         # Bedrock, metrics, SSM registration permissions
    task-role-gateway-policy.json                                 # extra task-role permissions for the Bedrock Gateway route
    README.md                                                      # ECS FIS sidecar, task prerequisites, and the Bedrock Gateway route
  injector/
    app.py                                                      # provider-agnostic fault injector
    Dockerfile
    requirements.txt
```
Note on the IAM policies: the STYLE_GUIDE shows a single `{experiment}-iam-policy.json`, but this experiment has separate principals and fault modes: the proxy-response FIS role, the direct ECS client-path FIS role, the SSM Automation role, and the injector's container task role. It ships one least-privilege policy per principal or mode; combining those permissions would weaken least privilege.

## Parameters (automation documentParameters)

`GatewayType` identifies the gateway contract: `agentcore` or `litellm`. `WorkloadRuntime` identifies the client runtime: `ecs`, `ec2`, `eks`, or `lambda`. These values describe the test context; they do not cause FIS to modify gateway configuration.

`InjectorId` selects the proxy's SSM namespace and is used only by proxy-response mode. For example, the live proving environment uses `INJECTOR_ID=ecs-fargate`, so the parameters live under `/bedrock-fis/ecs-fargate/`. A new installation can choose another value, but the container environment variable, Automation `InjectorId`, and SSM path must all match.

- `GatewayType` — `agentcore` | `litellm`; setup context only
- `WorkloadRuntime` — `ecs` | `ec2` | `eks` | `lambda`; setup context only
- `FaultType` — `503` | `429` | `529`; proxy-response mode only
- `FaultRate` — 0.0–1.0 share of requests faulted; proxy-response mode only
- `LatencyMs` — optional pre-error delay (ms); proxy-response mode only
- `Rules` — optional ordered JSON list of `{model_pattern, fault_type, fault_rate, latency_ms}`; first match wins
- `DurationSeconds` — active window before clean disable
- `InjectorId` — scopes the proxy SSM subtree; must equal the injector `INJECTOR_ID` env var
- `AutomationAssumeRole` — role assumed by SSM Automation to write and clean up proxy parameters

## Verification boundary

The experiment has separate verification claims:

- **Direct client-path mode:** the gateway and application configuration remain unchanged. The ECS client task's Bedrock Runtime egress is impaired, and the test measures degradation detection, fallback selection, fallback coverage, failover time, error rate, TTFT, and failback time.
- **Proxy response mode:** `agentcore` changes the inference provider target from direct Bedrock to the proxy. `litellm` changes the model deployment's upstream or `api_base` from direct Bedrock to the proxy.

In proxy response mode, the forward proxy uses its workload role to call Bedrock Runtime with a fresh SigV4 signature. A no-fault request must return a real HTTP 200 completion; a deterministic per-model SSM rule matrix must return 503, 429, and 529 through the same selected gateway; and `active=false` must restore real Bedrock completions.

The proxy mode does not claim to modify an unchanged direct AgentCore-to-Bedrock connection. It tests the documented provider/upstream target substitution while preserving the application-facing gateway contract. The direct ECS client-path mode is the mode that tests the unchanged route.

All proving resources remain available until the test owner confirms testing is complete. Resource deletion is not part of this experiment.

## Stop conditions & safety
- CloudWatch alarm stop condition on the app's own error rate or p99 latency; do not run open-loop.
- Define a hypothesis and fallback success thresholds before the run. Include critical-traffic coverage, maximum failover time, fallback error rate, p90/p99 latency, TTFT for streaming, and failback time.
- Size the fallback source Region's requests-per-minute and tokens-per-minute quotas for the planned traffic. Include input tokens, requested `max_tokens`, and model-specific output-token burndown. Check quotas separately for a different fallback source Region.
- Create equivalent alarms for primary and fallback paths using `InvocationThrottles`, `Invocations`, `InvocationClientErrors`, `InvocationServerErrors`, and `InvocationLatency`; use metrics without `ModelId` as well as model-dimensioned metrics.
- Non-prod account only unless the application/gateway owner and security review approve the endpoint change.
- The selected gateway must use an approved HTTPS/authentication edge for restricted traffic.
- Guaranteed fault rollback in proxy-response mode: the SSM doc writes `active=false` first and then deletes parameters on the happy path and on cancel/failure.
- A cancelled run leaves the proxy in clean pass-through; gateway rollback from proxy to direct Bedrock is a separate controlled configuration change.

## Observability (what the demo should show)
- Direct client-path mode: primary degradation detection, fallback selection, first successful fallback response, retry count, success-after-retry, fallback-model or second-profile invocations, end-to-end latency, TTFT, and failback time.
- Proxy-response mode: deterministic status and error-envelope handling, retry count, success-after-retry, fallback-model or second-profile invocations, and end-to-end latency.
- Selected gateway and proxy runtime metrics/logs without request bodies, prompts, or secrets.
- Bedrock CloudWatch metrics and CloudTrail model invocation events, including `additionalEventData.inferenceRegion` where applicable.
- `x-fault-injected`, `x-fault-model`, `x-fault-matched-pattern`, and `x-fault-execution-id` at the proxy boundary. LiteLLM may remove these headers before they reach the application boundary.

## Verification status
- Static: `app.py` compiles; all JSON valid, including the direct ECS client-path latency and packet-loss templates; automation YAML valid; fallback contract preflight tests pass.
- Functional: injector fault, fail-open, health, model-rule, and `/v1/models` discovery behavior are implemented and validated.
- Contract readiness: the fallback contract validates model/Region, quota inputs, retryable status codes, TTFT, failover, failback, CloudTrail, and tool-call criteria. `preflight.py --aws-readonly` reads model and quota metadata without requesting quota changes.
- Direct client-path templates: latency and packet-loss configurations are aligned with the documented `aws:ecs:task-network-*` prerequisites and Bedrock Runtime domain-source behavior. A live direct client-path game day has been run through registered FIS templates in the non-production account: packet loss and latency both completed successfully, produced primary connection timeouts, and the workload completed fallback tool calls from the alternate source Region. The application-impact stop alarm remained `OK`.
- Amazon Bedrock Gateway client path (preview): the same ECS packet-loss and latency actions were run through registered FIS templates against a task whose primary route calls a gateway on the Anthropic Messages API. The gateway path shares the Bedrock Runtime hostname, so the templates needed no change beyond a workload-specific stop alarm. Baseline: every agent task completed its tool call through the gateway. During 100% packet loss and during 8 seconds of latency, each agent task timed out on the gateway route twice, fell back to a direct call in the alternate source Region, and completed its tool call; the stop alarm stayed `OK` and the gateway route recovered when each action ended. Measured failover time was about 82 seconds per agent task, against about 98 seconds for the direct route, because the client tries every resolved address with the full timeout before it gives up on an attempt. Two findings: a newly granted caller received intermittent `403 access_denied` from the gateway for about five minutes after the IAM change, and the gateway authorizes model ARNs that can differ from the dated inference profile ID, so grant them with a trailing wildcard. Not covered: gateway-side retries, failover, and circuit breakers, which need a third-party provider and the Responses API.
- Agentic runbook: baseline, client-path fault, proxy-response, tool-call correctness, recovery, failback, and timestamp measurements are documented in `agentic-failover-game-day-runbook.md`.
- Optional hardened-edge live proof: API Gateway unsigned denial (403), AgentCore signed access, private VPC Link/ALB/ECS routing, six real Bedrock completions, deterministic 503/429/529 model-family matrix, and six-model recovery after deactivation are verified.
- Core direct-target live proof: a separate AgentCore Gateway direct inference provider target pointed at the HTTPS ECS/Fargate proxy. With the proxy in forward/Converse mode, all six model families returned deterministic mapped 503/429/529 responses, and the same six requests returned real Bedrock 200 `chat.completion` responses after deactivation. The service was restored to task definition revision 8 and the original inactive SSM rules after testing.
- LiteLLM live proof: pinned LiteLLM `v1.106.2` was deployed separately on private EC2 (`t4g.small`), ECS/Fargate ARM64, and EKS 1.33 Fargate. Each runtime used the OpenAI-compatible `api_base` configuration against the private proxy. Each returned six real Bedrock 200 completions, propagated the six-model 503/429/529 matrix as LiteLLM HTTP status/body error codes, and recovered all six to real 200 completions. LiteLLM stripped the proxy's custom fault headers, so header assertions belong at the proxy boundary.
- Runtime-specific findings: ECS required explicit ARM64 task definitions and GPT-6.1 destination-region foundation-model permissions. EKS Fargate required x86_64 image variants and explicit LiteLLM memory sizing to avoid startup OOM. EC2 used a private ARM64 instance with SSM-only management and no public IP. The shared private proxy used bearer authentication over the VPC path; because the account had no ACM certificate, this is a non-production proving shape and must be replaced with an approved private HTTPS edge for restricted or production use.
- Registered proxy-response FIS orchestration: a live FIS run in the non-production test account successfully started the registered SSM Automation, wrote the scoped `/bedrock-fis/agentic-resilience-proxy/` parameters, completed the bounded window, disabled the injector, and removed the parameters. The template uses a non-empty wildcard `Rules` JSON value because the SSM Automation API rejects an explicitly supplied empty string. The first live attempt exposed and resolved that parameter-validation issue; the corrected FIS run completed successfully. The current cluster has no running proxy task, so this proves FIS-to-SSM orchestration and cleanup, not an end-to-end gateway request through a live proxy.
