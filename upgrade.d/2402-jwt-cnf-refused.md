### a JWT bound to a key by a `cnf` claim is refused

Hangar accepts only Bearer tokens, and it checks no proof of possession: it reads no `DPoP` header and compares no client certificate. A JWT whose payload carries a `cnf` claim is bound by its issuer to a key, for example `cnf.jkt` for DPoP (RFC 9449) or `cnf["x5t#S256"]` for a client certificate (RFC 8705), so it is now refused with 401 and the message `Token is bound to a key by its cnf claim`. Before, Hangar accepted such a token as a plain Bearer token.

If your identity provider issues bound tokens to clients of Hangar, configure the client or the audience Hangar trusts to receive unbound Bearer tokens instead: turn off DPoP or certificate binding for that client in the provider. Tokens without `cnf` are accepted as before.
