# Phase 3.1 configuration comparison

Unless specified, Sarvam used Saaras v4 realtime with auto language, code-mixed finals, fast partials and 100 ms packets. AssemblyAI used the 3.7 Realtime Agent model with English and Hindi steering and 100 ms packets. All inputs were synthetic. Browser controls and startup trials are reported separately in the investigation. Offline backend prep used mono PCM16 at 16 kHz, with RNNoise only where indicated. Costs show incremental estimates after cache reuse.

| Campaign / condition | N | WER | CER | Entity P/R | Numeric | First partial / provider end-to-final (ms) | Errors | Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| direct / sarvam_rest | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 40.0% | — / — | 0 | 0.3734 INR |
| direct / sarvam_direct | 9 | 51.5% | 36.7% | 100.0% / 50.0% | 60.0% | 1062 / 97 | 0 | 0.3734 INR |
| direct / direct_same_pcm | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1080 / 95 | 0 | 0.3734 INR |
| direct / sarvam_pipeline | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1064 / 99 | 0 | 0.3734 INR |
| sarvam-config / sarvam_pipeline | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1064 / 99 | 0 | 0.0000 INR |
| sarvam-config / auto_native | 9 | 50.0% | 34.6% | 100.0% / 50.0% | 80.0% | 1070 / 181 | 0 | 0.3734 INR |
| sarvam-config / auto_roman | 9 | 60.3% | 45.4% | 100.0% / 50.0% | 60.0% | 1072 / 99 | 0 | 0.3734 INR |
| sarvam-config / oracle_native | 9 | 44.1% | 22.1% | 100.0% / 33.3% | 80.0% | 1064 / 128 | 0 | 0.2571 INR |
| sarvam-config / balanced | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 2061 / 109 | 0 | 0.3734 INR |
| providers / sarvam_pipeline | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1064 / 99 | 0 | 0.0000 INR |
| providers / assembly_agent | 9 | 58.8% | 49.0% | 100.0% / 16.7% | 20.0% | 1244 / — | 3 | 0.0043 USD |
| providers / fan_10 | 9 | 61.8% | 43.0% | — / 0.0% | 40.0% | 1128 / 108 | 0 | 0.3734 INR |
| providers / assembly_agent_fan | 9 | 88.2% | 84.8% | — / 0.0% | 20.0% | 1394 / — | 7 | 0.0025 USD |
| providers-serial / sarvam_pipeline | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1064 / 99 | 0 | 0.0000 INR |
| providers-serial / assembly_agent | 9 | 48.5% | 38.8% | 100.0% / 16.7% | 20.0% | 1067 / — | 0 | 0.0000 USD |
| providers-serial / fan_10 | 9 | 61.8% | 43.0% | — / 0.0% | 40.0% | 1128 / 108 | 0 | 0.0000 INR |
| providers-serial / assembly_agent_fan | 9 | 55.9% | 38.2% | — / 0.0% | 20.0% | 894 / — | 0 | 0.0030 USD |
| assembly-retry / assembly_agent | 3 | 47.8% | 39.6% | — / 0.0% | 0.0% | 1067 / — | 0 | 0.0039 USD |
| assembly-retry / assembly_agent_fan | 3 | 52.2% | 22.6% | — / 0.0% | 0.0% | 967 / — | 0 | 0.0027 USD |
| ablation / fan_20 | 3 | 58.3% | 36.0% | 100.0% / 33.3% | 66.7% | 1173 / 80 | 0 | 0.1354 INR |
| ablation / fan_10 | 3 | 62.5% | 35.2% | — / 0.0% | 33.3% | 1068 / 108 | 0 | 0.0000 INR |
| ablation / fan_10_rn | 3 | 54.2% | 35.2% | 100.0% / 33.3% | 33.3% | 1422 / 195 | 0 | 0.1354 INR |
| ablation / traffic_5 | 3 | 54.2% | 34.4% | — / 0.0% | 66.7% | 1084 / 168 | 0 | 0.1354 INR |
| ablation / traffic_5_rn | 3 | 62.5% | 41.6% | 100.0% / 33.3% | 33.3% | 1235 / 50 | 0 | 0.1354 INR |
| ablation / crowd_0 | 3 | 79.2% | 57.6% | — / 0.0% | 33.3% | 1239 / 81 | 0 | 0.1354 INR |
| ablation / crowd_0_rn | 3 | 83.3% | 51.2% | — / 0.0% | 66.7% | 1192 / 104 | 0 | 0.1354 INR |
| streaming / sarvam_pipeline | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1064 / 99 | 0 | 0.0000 INR |
| streaming / chunk_20 | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1309 / 100 | 0 | 0.3734 INR |
| streaming / chunk_40 | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1165 / 127 | 1 | 0.3734 INR |
| streaming / chunk_80 | 9 | 45.6% | 36.4% | 100.0% / 50.0% | 60.0% | 1536 / 95 | 0 | 0.3734 INR |
| streaming / short_tail | 9 | 48.5% | 37.3% | 100.0% / 50.0% | 60.0% | 1444 / 85 | 0 | 0.3087 INR |
| keyterms / fan_10 | 9 | 61.8% | 43.0% | — / 0.0% | 40.0% | 1128 / 108 | 0 | 0.0000 INR |
| keyterms / small_keyterms | 9 | 51.5% | 41.8% | 100.0% / 100.0% | 60.0% | 1237 / 103 | 1 | 0.2716 INR |
| keyterms / small_fixed | 9 | 60.3% | 45.7% | 60.0% / 50.0% | 40.0% | 1386 / 122 | 0 | 0.3734 INR |
| keyterms / medium_keyterms | 9 | 57.4% | 58.5% | 50.0% / 100.0% | 40.0% | 1542 / 173 | 0 | 0.3734 INR |
| keyterms / broad_keyterms | 9 | 64.7% | 72.2% | 44.4% / 66.7% | 40.0% | 1957 / 112 | 2 | 0.3381 INR |
| expanded / sarvam_pipeline | 48 | 38.2% | 33.5% | 100.0% / 62.1% | 76.0% | 1118 / 111 | 0 | 1.5983 INR |
| expanded / auto_native | 48 | 42.5% | 36.4% | 100.0% / 58.6% | 80.0% | 1129 / 193 | 1 | 1.5983 INR |

AssemblyAI does not expose a separate provider speech-end event in the tested protocol. Its final-from-input timing is in the JSON. No absolute timing comparison is made across different events. The JSON also contains raw and script-aligned scores, S/D/I, per-language results, queue waiting, offline preprocessing P95, and per-campaign process resources.

[All experiment metrics and comparisons](../evaluation/results/phase31/summary.json)
