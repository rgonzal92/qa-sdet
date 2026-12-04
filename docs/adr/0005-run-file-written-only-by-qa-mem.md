# The explorer's run file is written only by qa-mem case, record and finish

The explorer once wrote `.data/run-<slug>.json` by hand, which took "half of its finish window, measured on the laptop" (14f4150). Now `qa-mem case`, `qa-mem record` and `qa-mem finish` write it, checking each fragment as ingest checks it, and the guard denies the explorer any direct Write or redirect into it. The run file's shape is therefore a contract owned by the tool, not by the agent's instructions.
