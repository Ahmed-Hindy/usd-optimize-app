# USD Optimize App

Clean up OpenUSD scenes, inspect geometry, and find overlapping meshes. The Windows app includes NVIDIA’s USD Optimize runtime and works without a separate Python installation.

**[Download for Windows x64](https://github.com/Ahmed-Hindy/usd-optimize-app/releases/latest)** · [User guide](docs/gui.md) · [Command line](docs/gui.md#using-the-cli)

## Optimize your first scene

1. Extract the ZIP to a short path such as `C:\USD`. Long paths can prevent Windows from loading the app.
2. Open `usdopt-gui.cmd` and drag in a `.usd`, `.usda`, or `.usdc` file.
3. Choose **Safe Cleanup**, check the output path, and click **Run workflow**.

By default, the app saves an optimized copy beside the original. To work on just part of a scene, select prims in the **Scene** tab. **Clear selection** restores the whole scene.

![Safe Cleanup and the scene hierarchy in USD Optimize App](a.png)

## Choose a workflow

| Workflow | What it does |
| --- | --- |
| **Safe Cleanup** | Removes redundant materials, geometry attributes, and animation samples while preserving the scene hierarchy and mesh topology. |
| **Geometry Optimization** | Updates bounding boxes and reduces redundant geometry data. |
| **Find Overlaps** | Lists intersecting meshes without changing the scene. |

The **Overview** tab shows prim, face, and vertex counts. To see which issues appeared or disappeared after optimization, [set up the optional Scene Audit tool](docs/gui.md#compare-the-input-and-output).

[Operations](docs/operations.md) · [Build from source](docs/development.md) · [Apache 2.0 license](LICENSE)
