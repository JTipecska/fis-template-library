# Bedrock Gateway and Client-Path Fault Injection Architecture

## Decision

The experiment has two modes with different claims:

1. **Direct client-path impairment** is the default when validating failover on the unchanged production route. For ECS, FIS adds latency or packet loss to the Bedrock Runtime egress from the actual client task. The gateway and application configuration remain unchanged.
2. **Proxy response injection** is an optional deterministic mode for testing exact 503/429/529 handling, retries, fallback selection, and error translation. It temporarily substitutes a gateway provider/upstream endpoint with the proxy.

ECS with Fargate is the reference AWS runtime for the proxy and for the reusable direct client-path template. The proxy container can also run behind LiteLLM on EC2, ECS, or EKS. The two modes must not be reported as equivalent: direct client-path impairment tests the existing production route, while proxy response injection tests a temporary alternate route.

## Gateway and runtime parameterization

`GatewayType` identifies the gateway integration and `WorkloadRuntime` identifies the client workload that FIS can impair:

| GatewayType | WorkloadRuntime | Normal production path | Direct client-path mechanism | Proxy-response change |
|---|---|---|---|---|
| `agentcore` | `ecs` | ECS application -> AgentCore -> Bedrock | ECS task latency or packet loss | Temporary AgentCore provider target substitution |
| `agentcore` | `lambda` | Lambda -> AgentCore -> Bedrock | Lambda invocation delay or application fault flag | Temporary AgentCore provider target substitution |
| `litellm` | `ecs` | LiteLLM ECS -> Bedrock | ECS task latency or packet loss | Temporary LiteLLM upstream substitution |
| `litellm` | `ec2` | LiteLLM EC2 -> Bedrock | Application fault flag or runtime-specific mechanism | Temporary LiteLLM upstream substitution |
| `litellm` | `eks` | LiteLLM EKS -> Bedrock | Application fault flag or runtime-specific mechanism | Temporary LiteLLM upstream substitution |

The direct client-path templates currently cover ECS only. FIS and SSM do not change gateway configuration in that mode. In proxy-response mode, the gateway owner performs the temporary endpoint change and restores the direct Bedrock endpoint.

## Direct client-path impairment

The direct client-path template leaves this production route unchanged:

```text
Application or LiteLLM -> existing gateway/client path -> Bedrock Runtime
                                      ^
                                      FIS impairment on the client task egress
```

The reusable template targets one running ECS task tagged `FIS-Ready=True` and uses `aws:ecs:task-network-latency` with the Bedrock Runtime hostname as the source. It affects IPv4 egress only. The task must have `pidMode: task`, use a network mode other than `bridge`, be managed by Systems Manager, and meet the ECS Agent requirement for `flowsPercent`. The target domain is the source endpoint called by the client; an inference profile may process a request in another Region after the source endpoint is reached.

The template intentionally does not target AgentCore, LiteLLM, EC2, EKS, or Lambda resources. Those runtimes need their own supported FIS or application-level impairment mechanism. A packet-loss variant can use `aws:ecs:task-network-packet-loss`; a port blackhole is broader because it can drop HTTPS traffic to services other than Bedrock.

## LiteLLM connection and insertion design

LiteLLM's direct Bedrock provider uses boto3 and its runtime workload identity. The normal model entry is `bedrock/<model-id>` or an explicit `bedrock/converse/<model-id>` route. Adding `api_base` to that entry does not turn the boto3 Bedrock call into an HTTP proxy call.

The minimal fault lane uses LiteLLM's documented OpenAI-compatible provider route instead:

```text
Application -> LiteLLM /chat/completions
           -> model alias -> openai/<model-id>
           -> HTTPS fault proxy /v1/chat/completions
           -> fresh SigV4 request from proxy workload role
           -> Bedrock Runtime
```

The application-facing LiteLLM URL and model alias remain unchanged. The temporary deployment entry changes only `model` from `bedrock/...` to `openai/...`, adds `api_base=https://<proxy>/v1`, and supplies a proxy bearer key. The proxy validates that key, applies the SSM rule, and signs its own Bedrock request. The proxy key and LiteLLM control-plane key are separate secrets.

EC2, ECS, and EKS do not change this request contract. They change how LiteLLM reaches the proxy and how its proxy key is delivered: instance secret/network controls on EC2, task secret and service networking on ECS, and Kubernetes/external Secret plus Service/NetworkPolicy on EKS. The LiteLLM workload retains Bedrock IAM for the direct rollback lane; the proxy workload owns Bedrock IAM in the temporary lane. See `litellm-test/` for the shared configuration and smoke client.

## Request paths

Direct client-path mode:

```text
Normal and experiment route:
Application -> gateway -> direct Bedrock integration -> model
                                      ^
                                      FIS impairs the client task's Bedrock egress
```

Proxy response mode:

```text
Normal production:
Application -> gateway -> direct Bedrock integration -> model

Experiment window:
Application -> same gateway -> proxy provider/upstream -> Bedrock Runtime -> model

FIS -> SSM Automation -> SSM Parameter Store -> proxy configuration
```

For AgentCore, the proxy is a direct inference-provider target endpoint. For LiteLLM, the proxy is the configured model deployment upstream. The optional hardened edge variant may add API Gateway IAM, VPC Link, and a private ALB in front of the proxy, but those components are not required by the core experiment.

The FIS control path is separate from the request path in proxy response mode:

```text
FIS experiment
    -> SSM Automation
    -> SSM Parameter Store: /bedrock-fis/{InjectorId}/*
    -> ECS/Fargate proxy reads a short-lived cached configuration
```

## Runtime and endpoint requirements

ECS/Fargate is the recommended AWS proving runtime because it supplies task roles and a managed container lifecycle. LiteLLM customers may run the same image alongside LiteLLM on EC2, ECS, or EKS. In every case, the proxy must have:

- An HTTPS endpoint reachable by the gateway.
- The gateway's provider/upstream request contract.
- A task or workload role that can read the selected SSM namespace and invoke approved Bedrock resources.
- A safe authentication design for any restricted or customer-facing traffic.

An unauthenticated public endpoint is limited to synthetic non-production proving. API Gateway IAM, VPC Link, and a private ALB are optional edge-hardening components, not a requirement of AgentCore inference targets or LiteLLM.

## Target configuration

The normal production target remains direct:

```text
AgentCore inference provider target -> Bedrock Runtime
LiteLLM model deployment -> Bedrock Runtime
```

During a controlled experiment window, the gateway owner changes only the gateway's provider/upstream endpoint:

```text
AgentCore inference provider target -> HTTPS proxy -> Bedrock Runtime
LiteLLM model deployment -> HTTPS/private proxy -> Bedrock Runtime
```

The application-facing gateway endpoint and request contract remain unchanged. The FIS experiment changes only SSM fault state; it does not modify AgentCore, LiteLLM, EC2, ECS, or EKS configuration. Rollback restores the original direct Bedrock endpoint.

## Proxy behavior

For every request, the proxy extracts the model or inference-profile identifier and evaluates the ordered SSM rules:

1. If `active=false`, no rule is applied.
2. If a model rule matches and its sampled rate fires, the proxy returns the configured Bedrock-shaped 503, 429, or 529 response without calling Bedrock.
3. Otherwise, the proxy creates a fresh SigV4 request with the ECS task role and calls Bedrock Runtime.
4. The proxy translates the Bedrock response to the response contract expected by the AgentCore inference target.

The proxy never forwards the AgentCore signature to Bedrock. The two signatures authenticate different hops and cover different URLs.

## Authentication and authorization

| Hop | Authentication | Authorization boundary |
|---|---|---|
| Application -> gateway | Existing AgentCore or LiteLLM application authentication | The gateway's existing caller policy |
| AgentCore -> proxy | The configured AgentCore outbound credential provider, such as `GATEWAY_IAM_ROLE` | The proxy's approved HTTPS authentication edge; validate the caller for restricted traffic |
| LiteLLM -> proxy | The existing service-to-service mechanism for the EC2, ECS, or EKS deployment | The proxy edge and network policy |
| Proxy -> Bedrock Runtime | Fresh SigV4 using the ECS task role or the equivalent workload role | `bedrock:InvokeModel` and, if streaming, `bedrock:InvokeModelWithResponseStream` scoped to approved model/profile ARNs |
| FIS/SSM -> SSM parameters | IAM role assumption | Parameter-path-scoped SSM permissions under `/bedrock-fis/{InjectorId}/*` |

The core experiment must not assume that an ALB or a network boundary authenticates the caller. For restricted or production traffic, use the approved service-to-service authentication edge. API Gateway IAM plus VPC Link is one optional implementation; it is not the default AgentCore architecture.

## Fault controls

The experiment uses one namespace per proxy:

```text
/bedrock-fis/{InjectorId}/active
/bedrock-fis/{InjectorId}/fault_type
/bedrock-fis/{InjectorId}/fault_rate
/bedrock-fis/{InjectorId}/latency_ms
/bedrock-fis/{InjectorId}/rules
/bedrock-fis/{InjectorId}/execution_id
```

SSM Automation writes all values first and `active=true` last. On completion, cancellation, or failure it writes `active=false` before cleanup. The proxy caches configuration for a bounded TTL and fails open to real Bedrock pass-through if SSM is unavailable.

For independent concurrent campaigns, use a separate proxy and `InjectorId` per campaign. Multiple writers must not update one shared `rules` parameter because the last writer would replace the complete rule set.

## Observability and game-day measurements

For both modes, define the hypothesis and record the primary and fallback source Regions, model or inference-profile IDs, retry settings, and test load before starting. Measure:

- Fault start time.
- Primary degradation detection and alarm time.
- Fallback selection time.
- First successful fallback response.
- Fallback error rate and p90/p99 latency.
- TTFT for streaming calls; use application-level measurement because Bedrock's `TimeToFirstToken` does not cover the complete gateway/network path.
- Failback time.

For non-streaming calls, use `InvocationLatency` and application end-to-end latency. For streaming calls, use `TimeToFirstToken` and application-level TTFT. Review `InvocationThrottles`, `Invocations`, `InvocationClientErrors`, and `InvocationServerErrors` with and without the `ModelId` dimension. Calculate throttle rate as `InvocationThrottles / (Invocations + InvocationThrottles)`.

Before a fallback game day, confirm the fallback source Region has enough requests-per-minute and tokens-per-minute quota for the planned traffic. Include input tokens, requested `max_tokens`, and output-token burndown in the estimate. Treat `EstimatedTPMQuotaUsage` as a trend signal rather than the sole capacity measurement. If the fallback calls from a different source Region, check that Region separately.

For proxy response mode, also correlate `x-fault-injected`, `x-fault-model`, `x-fault-matched-pattern`, and `x-fault-execution-id`. The proxy custom headers may be removed by LiteLLM, so assert them at the proxy boundary and assert status/body at the application boundary.

## Agentic fallback contract

The experiment validates an agentic task, not only a successful model request. The workload contract must define:

- Retryable status codes and bounded attempts.
- Backoff and jitter limits.
- Primary and fallback model or source Region.
- Prompt and tool-schema compatibility.
- Idempotency rules for retried tool calls.
- Behavior for partially completed tool calls.
- Fallback error-rate, failover-time, failback-time, and TTFT thresholds.

A run passes only when required agent tool calls complete without duplicate side effects and the task reaches its expected terminal state. The example contract and game-day runbook are in `fallback-test-contract.example.json` and `agentic-failover-game-day-runbook.md`.

## Rollback

Rollback order is:

1. Set the proxy's `active` parameter to `false` or stop the FIS experiment.
2. Wait at least one proxy configuration-cache TTL.
3. Confirm real Bedrock completions through the selected gateway.
4. Restore the selected gateway's direct Bedrock provider/upstream endpoint if the proxy is no longer required.
5. Keep the proving resources available until the test owner confirms testing is complete.

No cleanup or resource deletion is part of the experiment runbook. Resource teardown requires a separate explicit operator decision.

## Live non-production proof

The direct ECS client-path templates were registered and run in a dedicated non-production test environment. The workload task used `enableFaultInjection=true`, `pidMode: task`, an AWS FIS SSM sidecar, active `FIS-Ready=True` targeting, and an application-impact CloudWatch alarm. Both packet loss and latency runs completed through AWS FIS. Primary calls timed out, the workload switched to the alternate source Region, fallback calls succeeded, and the agent completed its tool call on the fallback route. The alarm stayed `OK` and FIS restored the client path at the end of each run.

The test workload creates a fresh Bedrock Runtime client for each attempt. This was necessary to ensure connection pooling did not hide a newly injected client-path fault.

The core direct-target implementation was validated in a dedicated non-production AWS account and Region using a separate AgentCore Gateway whose inference provider endpoint was the HTTPS ECS/Fargate proxy endpoint. No API Gateway, VPC Link, or private ALB was used in this target path. A no-fault request returned a real Bedrock completion; SSM-selected rules returned 503, 429, and 529 through the direct provider target. The public proving service was restored to echo mode after testing, and no resources were deleted.

An optional hardened-edge variant was also validated with an API Gateway HTTP API, VPC Link, private ALB, and ECS service. That variant proved IAM edge denial, private routing, real completions, the fault matrix, and recovery. It is not required by the direct client-path experiment or the core proxy-response contract.

## Non-goals and limitations

The direct client-path template currently covers ECS tasks only. It does not claim to provide one portable FIS network action for EC2, EKS, or Lambda. Use the supported action for the actual client runtime or an application-level fault flag that selects the fallback route.

The proxy mode does not transparently intercept an unchanged managed AgentCore-to-Bedrock connection. AgentCore does not expose a user-controlled egress hook for arbitrary HTTP fault responses. The proxy mode is therefore a controlled AgentCore target substitution or LiteLLM upstream substitution that preserves the application-facing gateway endpoint but does not test an untouched direct provider connection.

The proxy must not be deployed in forward mode behind an unauthenticated public edge for customer or production traffic. A public edge may be used for synthetic non-production proving only, or replaced with the optional authenticated edge variant.
