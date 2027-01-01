# Design proposal: search over method structures

**Status: proposal with an offline prototype. No instrument was used.** The
prototype and its evidence are in
[Offline LC method discovery](lc-method-discovery-results.md).

Method development usually fixes a structure, such as one linear gradient, and
tunes its settings. This proposal lets a search change the structure too: how
many gradient segments, which ones are holds, and later which detectors to use.
A scientist states what the measurement must resolve. The search returns the
cheapest structure that a calibrated model says will do it, and the model's
reasons to doubt that answer.

A simulated candidate is a hypothesis. It becomes evidence only after someone
runs it and the usual analysis accepts the result.

## What to take from detector design

| Source | What it shows | What this proposal uses |
| --- | --- | --- |
| [Krenn, Drori and Adhikari](https://doi.org/10.1103/PhysRevX.15.021012) ([arXiv v1](https://arxiv.org/abs/2312.04258)) | A flexible optical layout turns a discrete search into a continuous one. The human design was re-optimized for each target, so a win reflects structure as well as settings. About 1.5 million CPU-hours. | One flexible structure that contains the fixed ones, a tuned baseline, and simplification afterward. |
| Same paper | With too few frequency points the search "finds pathological solutions which place very narrow resonances precisely at the evaluated frequency". Sensitivity to perturbed parameters was checked after the search. | Look for exploitation deliberately, and put robustness inside the search. |
| [SPROUT](https://arxiv.org/abs/2511.19364) | A neural surrogate replaces a simulator that needs about 1.2 s per call and finite-difference gradients. Finesse still verifies the designs. The authors call their speed comparison loose. | Always verify outside the search model. Add a surrogate only if the simulator is the bottleneck. |
| [Differometor](https://github.com/artificial-scientist-lab/Differometor) | A differentiable simulator can remove the need for that surrogate. | Write the model so exact derivatives are available, then test whether they help. |
| [VALLEY](https://arxiv.org/abs/2612.12932) (preprint) | In its own ablation, replacing the optimizer with restarted L-BFGS cost 2.64 loss units and replacing warm starts with quasi-random starts cost 0.58. Dropping successive halving cost 0.06. | Ablate each component. Do not adopt one because it won elsewhere. |

We read the arXiv version of the Krenn paper, not the final journal text.

## Who owns what

No new package, campaign runtime or optimizer is needed.

| Part of the problem | Owner | Exists today | Missing |
| --- | --- | --- | --- |
| Retention, width, resolution, solvent and cycle time | `measure` | `measure_retention_fit()`, `measure_predict_separation()`, `measure_gradient_program()`, and `measure_separation_probability()` for many programs and parameter draws in one call | Nothing for this problem |
| Which programs an instrument can run | `measure` | `measure_method_space()`, `measure_method_feasibility()`, from [#92](https://github.com/JamesHWade/measure/issues/92) | Nothing for this problem |
| Whether a predicted panel is acceptable | `measure` objectives, [#93](https://github.com/JamesHWade/measure/issues/93) | Critical resolution for one prediction, and the probability of reaching it over calibrated uncertainty | Errors shared by every draw, such as a wrong retention law |
| Which model and data support the prediction | `measure-service` | Method declarations, evidence snapshots | A versioned observation model that names its calibration, draws and support limits |
| What a wrong release or another injection costs | Suppose, [#22](https://github.com/JamesHWade/suppose/issues/22) | Decision cases are planned | The loss that turns acceptance probability into a choice |
| Whether to spend an injection, and when to stop | BO-MCP | Campaign planning and budgets | Accepting an externally proposed method as a candidate |

The structure search itself is a study script here. Move it only when a second
technique needs the same code. Its JAX copy of the retention and width
equations stays with it. `measure` owns those calculations, and the study checks
its copy against them. It is not a service method and is not packaged as one.

## The LC problem

The caller supplies required analytes, calibrated models and an instrument
space. The search chooses a runtime, one to six segments, a hold flag for each
and the composition at each knot. The map from search coordinates to a program
always gives a runnable method, in minutes and solvent fraction, inside the
composition, segment and slope limits.

It minimizes injection-to-injection cycle time subject to three conditions:

1. Every pair of required analytes reaches the required resolution under every
   development draw of the calibrated uncertainty.
2. Every band leaves inside the acquisition window.
3. The program stays where the retention model was calibrated.

A second stage removes knots and flattens ramps while cycle time stays within a
declared tolerance. The program is then rounded to what an operator would type
and judged again with draws the search never saw, a different retention law, the
`measure` package, and a column model that does not share the width equation.

## Extension to SEC detectors

Choosing among refractive index, UV, light scattering and viscometry has the
same shape: a discrete subset plus continuous settings, with a cost for each
detector. It should wait. The search will exploit any error in the forward
model, and the LC study shows how quickly that happens. Start only when all of
these exist:

- a calibrated forward model for each detector, with noise, inter-detector
  delay and band broadening estimated from data
- paired injections of the same reference materials with the full detector set,
  so that dropping a detector can be checked against measurements
- an independent reference value for the reported quantity, such as molar mass
- a stated decision that a cheaper subset must not change
