# Guest capacity qualification

The single-guest probe records block device and partition sizes, the root,
runner-home and staging mounts, and filesystem usable bytes and inodes from
inside the disposable guest. A missing staging directory is unobserved, not
zero. This probe does not stage inputs and cannot by itself qualify Core.

During an independently authorized Core qualification, capture the same
measurements immediately before and after the real pinned dependency staging
in the same guest, using the path where staging and tests actually write.
Record the exact guest identity, image and source pins with both observations.
A configured virtual disk size or boot-finished marker alone is not a pass.

- Full disk but small root partition: check cloud-init partition growth.
- Expanded partition but small filesystem: check filesystem resize.
- Both expanded: check the actual staging mount, byte headroom and inodes.
- Missing data, another guest, or a different mount is not a capacity verdict.

This change adds no runner access, boot, staging, or deployment. Existing
qualification permissions and cleanup evidence still apply.
