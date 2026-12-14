{ lib, ... }:
let
  # rag for open webui
  auxModels = {
    embed = {
      repo = "ggml-org/embeddinggemma-300M-GGUF";
      file = "embeddinggemma-300M-Q8_0.gguf";
      server = {
        embeddings = true;
        ctx-size = 2048;
        batch-size = 2048;
        ubatch-size = 2048;
      };
    };
    rerank = {
      repo = "gpustack/bge-reranker-v2-m3-GGUF";
      file = "bge-reranker-v2-m3-Q8_0.gguf";
      server = {
        reranking = true;
        ctx-size = 4096;
        batch-size = 4096;
        ubatch-size = 4096;
      };
    };
  };
  # measured with llama-bench (4096 prompt): all experts on the cpu and big
  # batches beat keeping some experts on the gpu. pp 451 -> 1165 t/s, tg 26.
  # n-cpu-moe 26 with ub 512 was 496 / 28, ub 2048 doesn't fit next to experts
  gemmaPlacement = {
    n-cpu-moe = 30;
    batch-size = 2048;
    ubatch-size = 2048;
  };

  # 6 GB of VRAM and 64 GB of RAM: MoE models with the experts in RAM, or
  # small enough for the GPU. Section names are what requests ask for
  models = {
    "qwen3.6-35b" = {
      repo = "unsloth/Qwen3.6-35B-A3B-GGUF";
      file = "Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf";
      mmproj = "mmproj-F16.gguf";
      # 40 layers, hybrid Gated DeltaNet + attention (small KV cache), 3B active
      server = {
        ctx-size = 65536;
        n-cpu-moe = 40;
        batch-size = 2048;
        ubatch-size = 2048;
      };
    };
    "qwen3.5-4b" = {
      repo = "unsloth/Qwen3.5-4B-GGUF";
      file = "Qwen3.5-4B-UD-Q4_K_XL.gguf";
      mmproj = "mmproj-F16.gguf";
      # 2.9 GB: fits entirely in 6 GB VRAM for fast background reflection and triage
      server.ctx-size = 65536;
    };
    gemma-4-26b = {
      repo = "unsloth/gemma-4-26B-A4B-it-GGUF";
      file = "gemma-4-26B-A4B-it-UD-Q4_K_XL.gguf";
      mmproj = "mmproj-F16.gguf";
      server = gemmaPlacement // {
        ctx-size = 65536;
      };
    };
    "nemotron-3.5-lightning" = {
      repo = "ggml-org/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-GGUF";
      file = "NVIDIA-Nemotron-3.5-Lightning-30B-A3B-Q4_0.gguf";
      # hybrid, few attention layers, so 4 layers of experts still fit next to
      # big batches: pp 356 -> 1086 t/s, tg 32 -> 33.5 (52 layers)
      server = {
        ctx-size = 65536;
        n-cpu-moe = 48;
        batch-size = 2048;
        ubatch-size = 2048;
      };
    };
    "nemotron-3.5-bolt" = {
      repo = "unsloth/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF";
      file = "NVIDIA-Nemotron-3.5-Bolt-E4B-UD-Q4_K_XL.gguf";
      mmproj = "mmproj-Q8_0.gguf";
      server.ctx-size = 65536;
    };
    # gemma without thinking for home assistant, ha can't turn it off per request.
    # bolt is faster (0.5s) but a quarter of its tool calls come back as raw text
    assist = {
      repo = "unsloth/gemma-4-26B-A4B-it-GGUF";
      file = "gemma-4-26B-A4B-it-UD-Q4_K_XL.gguf";
      server = gemmaPlacement // {
        ctx-size = 32768;
        # not reasoning = off, with that tool calls sometimes come back as raw text
        chat-template-kwargs = builtins.toJSON { enable_thinking = false; };
      };
    };
  };
in
{
  # tuned for 6 GB of vram and 64 GB of ram, a host with other hardware sets its own
  services.oracle.llama = {
    models = lib.mkDefault models;
    auxModels = lib.mkDefault auxModels;
  };
}
