# USD Optimize App

Clean up OpenUSD scenes, inspect geometry, and find overlapping meshes. The Windows app includes NVIDIA’s USD Optimize runtime and works without a separate Python installation.

**[Download for Windows x64](https://github.com/Ahmed-Hindy/usd-optimize-app/releases/latest)** · [User guide](docs/gui.md) · [Command line](docs/gui.md#using-the-cli)

## Optimize your first scene

1. Extract the ZIP to a short path such as `C:\USD`. Long paths can prevent Windows from loading the app.
2. Open `usdopt-gui.cmd` and drag in a `.usd`, `.usda`, or `.usdc` file.
3. Choose **Safe Cleanup**, check the output path, and click **Run workflow**.

By default, the app saves an optimized copy beside the original. To work on just part of a scene, select prims in the **Scene** tab. **Clear selection** restores the whole scene.

![USD Optimize App v0.4.0 with Safe Cleanup selected and stage statistics in the Overview tab](docs/screenshots/v0.4.0/overview.png)

## Choose a workflow

| Workflow | What it does |
| --- | --- |
| **Safe Cleanup** | Removes redundant materials, geometry attributes, and animation samples while preserving the scene hierarchy and mesh topology. |
| **Geometry Optimization** | Updates bounding boxes and reduces redundant geometry data. |
| **Find Overlaps** | Lists intersecting meshes without changing the scene. |

## Compare with Scene Audit

After [setting up the optional Scene Audit tool](docs/gui.md#compare-the-input-and-output), check **Compare with Scene Audit** before running Safe Cleanup or Geometry Optimization. The **Audit** tab shows new, fixed, and unchanged findings. Filter by severity to focus on errors or warnings.

![The Audit tab shows a successful optimization with 67 unchanged findings and no new or fixed findings](docs/screenshots/v0.4.0/scene-audit.png)

<details>
<summary>Find an affected prim in the scene</summary>

Choose a finding and click **Select prim**. The **Scene** tab opens with that prim selected for the next run.

![The Scene tab highlights the Sun light selected from the audit results](docs/screenshots/v0.4.0/selected-prim.png)

</details>

[Operations](docs/operations.md) · [Build from source](docs/development.md) · [Apache 2.0 license](LICENSE)
