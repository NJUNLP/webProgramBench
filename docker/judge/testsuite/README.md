# Judge runner bundles

For prerequisites, build commands and distribution, see [Build a judge runner](../../../docs/publishing.md#build-a-judge-runner).

The [evaluation workbench](../../../docs/evaluation.md) lists the versions in the image's publication index. Each group copies its selected publication to `/workspace/evaluations/<run>/package` and removes `/opt/wcs/judge-bundle` from its own runner container. A retry on the same container can verify and copy the prepared publication from its preceding attempt. The evaluation plan records the runner image ID and publication identities.
