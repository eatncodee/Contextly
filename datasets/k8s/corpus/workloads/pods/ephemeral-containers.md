# Ephemeral Containers

*Feature state: Kubernetes v1.25 [stable]*

This page provides an overview of ephemeral containers: a special type of container
that runs temporarily in an existing pod to
accomplish user-initiated actions such as troubleshooting. You use ephemeral
containers to inspect services rather than to build applications.

## Understanding ephemeral containers

Pods are the fundamental building
block of Kubernetes applications. Since Pods are intended to be disposable and
replaceable, you cannot add a container to a Pod once it has been created.
Instead, you usually delete and replace Pods in a controlled fashion using
deployments.

Sometimes it's necessary to inspect the state of an existing Pod, however, for
example to troubleshoot a hard-to-reproduce bug. In these cases you can run
an ephemeral container in an existing Pod to inspect its state and run
arbitrary commands.

### What is an ephemeral container?

Ephemeral containers differ from other containers in that they lack guarantees
for resources or execution, and they will never be automatically restarted, so
they are not appropriate for building applications.  Ephemeral containers are
described using the same `ContainerSpec` as regular containers, but many fields
are incompatible and disallowed for ephemeral containers.

- Ephemeral containers may not have ports, so fields such as `ports`,
  `livenessProbe`, `readinessProbe` are disallowed.
- Pod resource allocations are immutable, so setting `resources` is disallowed.
- For a complete list of allowed fields, see the EphemeralContainer reference
  documentation.

Ephemeral containers are created using a special `ephemeralcontainers` handler
in the API rather than by adding them directly to `pod.spec`, so it's not
possible to add an ephemeral container using `kubectl edit`.

Like regular containers, you may not change or remove an ephemeral container
after you have added it to a Pod.

**Note:**
Ephemeral containers are not supported by static pods.

## Uses for ephemeral containers

Ephemeral containers are useful for interactive troubleshooting when `kubectl
exec` is insufficient because a container has crashed or a container image
doesn't include debugging utilities.

In particular, distroless images
enable you to deploy minimal container images that reduce attack surface
and exposure to bugs and vulnerabilities. Since distroless images do not include a
shell or any debugging utilities, it's difficult to troubleshoot distroless
images using `kubectl exec` alone.

When using ephemeral containers, it's helpful to enable process namespace
sharing so
you can view processes in other containers.

## Access control {#access-control}

Adding an ephemeral container to a running Pod uses the Pod's
`ephemeralcontainers` subresource rather than being writable via `pod.spec`.
This is a deliberate design choice. Some admission plugins and security policies don't recognize ephemeral containers, and treating
ephemeral container creation as a distinct API surface lets cluster
administrators make an explicit decision about who may add containers to
already-running Pods.

For the same reason, the `pods/ephemeralcontainers` subresource is **not**
included in the default `admin` and `edit`
user-facing ClusterRoles.
To allow users to add ephemeral containers (for example, by running
`kubectl debug`),
cluster administrators must grant the `patch` (and typically `update`) verb
on `pods/ephemeralcontainers` explicitly. See
Debug Running Pods: Permissions for ephemeral containers
for recommended approaches.

## What's next

* Learn how to debug pods using ephemeral containers.
