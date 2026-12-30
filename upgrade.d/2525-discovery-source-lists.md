### a discovery source list has to be a list

`allowed_namespaces` and `denied_namespaces` of a `kubernetes` source, and
`allowed_mount_paths` of a `docker` source, have to be lists of non-empty
strings. The gateway no longer starts with any other value in one of them, and
`POST /api/discovery/sources` answers 422. The error names the key. The two
namespace lists are also checked where they are still read from
`discovery.security`, when there is a `kubernetes` source.

A text used to be read character by character, and an empty text, a mapping or
an entry that is empty or not a string was accepted too. With a number the
gateway started without the source. Write a list, also for a single name:

```yaml
discovery:
  sources:
    - type: kubernetes
      allowed_namespaces: [team-a]    # not: team-a
```

An empty list and a key that is not set mean what they meant before.
