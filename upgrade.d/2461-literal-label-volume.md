### a `mcp.hangar.volumes` label with a `$` in a host path is refused

This concerns you if a Docker discovery source sets `allowed_mount_paths` and a container it discovers in `container` mode has a `$` in a host path of its `mcp.hangar.volumes` label. Without `allowed_mount_paths` every label volume was refused already, and volumes declared in `config.yaml` still expand `~` and environment variables.

The label's path is now literal. Before, it was compared with `allowed_mount_paths` as written, and the gateway's environment variables were expanded in it when the container was started, so the directory that was mounted could differ from the one that was checked, and could be outside `allowed_mount_paths`. A container with such a label is no longer registered, and `docker_discovery_label_volumes_refused` names it in the log. Labels can come from the image as well as from the command that created the container.

List the labels of your discovered containers with `docker ps -a --filter label=mcp.hangar.enabled=true --format '{{.Names}} {{.Label "mcp.hangar.volumes"}}'`. Where a path has a `$`, write the full path in the label, or declare the server in `config.yaml`. If you did not put the variable there yourself, check which directory was mounted.
