
## plain-operator/

The operator's install as plain YAML (Phase 7A), before it became a Helm chart.
Kept to show what the chart's templates render to.

**Do not apply.** The live operator is installed by Helm from `charts/tenant-operator/`.
Applying these files would create a second owner for the same objects.