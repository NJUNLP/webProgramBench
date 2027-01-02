<h1 align="center"><img src="docs/assets/wordmark.svg" width="520" alt="webProgramBench (ICLR 2027)"></h1>
<h3 align="center">Can Coding Agents Reconstruct Live Applications from Scratch via Black-Box Interaction?</h3>

<p align="center">
  <a href="https://webprogrambench.com/"><img src="docs/assets/project-website.svg" height="28" alt="Project Website"></a>
  &nbsp;
  <a href="https://arxiv.org/pdf/2612.44359"><img src="docs/assets/arxiv.svg" height="28" alt="arXiv PDF"></a>
</p>

<p align="center">
  <img src="docs/assets/websites.svg" width="20" height="20" align="absmiddle" alt=""> <strong>40</strong> Enterprise SaaS Apps &nbsp; · &nbsp; <img src="docs/assets/models.svg" width="20" height="20" align="absmiddle" alt=""> <strong>5</strong> Models &nbsp; · &nbsp;
  <img src="docs/assets/tests.svg" width="20" height="20" align="absmiddle" alt=""> <strong>14,302</strong> Validated tests &nbsp; · &nbsp; <img src="docs/assets/assertions.svg" width="20" height="20" align="absmiddle" alt=""> <strong>526,229</strong> Assertions
</p>

<p align="center">
  <img src="docs/assets/website-mosaic.png" width="100%" alt="The 40 reference websites in webProgramBench, with 14,302 cross-layer tests and 526,229 assertions">
</p>

- **Black-box reconstruction.** Coding agents rebuild working applications without access to the original source code.
- **Live websites.** Agents explore real workflows to discover how each site handles permissions, input validation, and data updates.
- **Automated test generation.** During benchmark construction, agents generate executable tests and refine them against the original websites.
- **Three-layer evaluation.** Hidden tests check what users see, what the server returns, and what the database stores.
- **Reproducible evaluation.** Each implementation is saved as a Docker image so researchers can rerun the same tests without repeating inference.

## 🌐 News

- 📬 **2027-01-02** — Submit your evaluation results through [webProgramBench-submissions](https://github.com/NJUNLP/webProgramBench-submissions).
- 📊 **2027-01-02** — We added results for **GLM-5.4 High** and **GLM-5.2** to the [leaderboard](https://webprogrambench.com/#results).
- 🚀 **2026-12-28** — We open-sourced **webProgramBench**!
- 🎉 **2026-12-17** — [webProgramBench](https://arxiv.org/pdf/2612.44359) has been accepted at **ICLR 2027**!

## 📚 Table of Contents

- 🛠️ [Install WCS](docs/environment.md#check-out-the-release-and-install-wcs)
- 🔑 [Configure models and API keys](docs/environment.md#configure-the-workspace-and-models)
- 🐳 [Prepare Docker images](docs/environment.md#prepare-the-docker-images)
- 🚀 [Run inference](docs/inference.md)
- 🔍 [Inspect images and trajectories](docs/inference.md#find-the-image-and-trajectory)
- 📊 [Evaluate candidates and read scores](docs/evaluation.md)
- 📦 [Submit candidate images and evaluation results](docs/publishing.md)

---

# WebProgramBench

WebProgramBench runs coding agents against reference websites and evaluates the resulting implementations with published testsuites. A run starts an isolated inference environment, saves the agent's implementation as a Docker image, and evaluates that image with a separate trusted runner.

The image catalogs cover **20 websites**. Each website has a judge runner and five candidate implementations, one per model. You can [download a single website](docs/environment.md#pull-a-subset) and evaluate the released candidates without running inference. The images require read access to the NJUNLP packages on GHCR.

1. [Prepare the environment](docs/environment.md) — install WCS, configure PostgreSQL and models, and pull the release images with `wcs-baseboard image pull`.
2. [Run inference](docs/inference.md) — submit a batch and collect candidate images and trajectories.
3. [Evaluate results](docs/evaluation.md) — select packages from a judge runner image, compare candidates against the reference, and read the scores.

Both the Dashboard and the CLI are covered.

**Optional** · [Submit candidate images and evaluation results](docs/publishing.md) in one pull request. Local inference and evaluation need no publishing credentials.

---

<a id="citation"></a>
## 📖 Citation

If you find webProgramBench useful, please cite our [ICLR 2027 paper](https://arxiv.org/pdf/2612.44359).

<!-- Draft citation. Verify author order against OpenReview before release. -->
```bibtex
@inproceedings{zhang2027webprogrambench,
  title     = {{WebProgramBench}: Can Coding Agents Reconstruct Live Applications
               from Scratch via Black-Box Interaction?},
  author    = {Xuanwang Zhang and Yuteng Han and Xinyu Liu and Junze Zhu and
               Kaiyuan Peng and Yumeng Zhang and Kunze Meng and Yanquan Chen and
               Mingyu Pei and Zheng Ma and Lewei Lu and Zhen Wu and Xinyu Dai},
  booktitle = {International Conference on Learning Representations},
  year      = {2027},
  url       = {https://arxiv.org/pdf/2612.44359}
}
```
