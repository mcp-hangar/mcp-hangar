### a retry's answers count against the payload limits and reach a policy-governed upstream

A front-door `tools/call` retry that carries `inputResponses` (SEP-2322) is no longer refused with `input_responses_uninspected` when a server it may reach has an L7 egress policy. The policy reads the answers instead. In Enforce, a secret one of its `secretPatterns` matches denies the retry; in Audit it is recorded and the retry goes through.

The L7 `arguments.maxPayloadBytes` and the `max_bytes` of the `payload_size` validator now count a retry's answers together with its arguments, so the limit bounds what the upstream receives. A call without answers is measured as before. If retries near a limit are refused after the upgrade, raise the limit to cover the arguments and the answers together.

A custom `IValidator` or `IMutator` keeps seeing the arguments only. To inspect or rewrite a retry's answers, give it an `inspects_input_responses` attribute that is `True`. It then gets a second pass with `part == "inputResponses"`: a validator receives the request with its arguments and answers, and a mutator receives the answers.
