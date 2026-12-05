- Browser models (track M1): the `detector` and `unet` engines run in ONNX Runtime Web (1.30.0, WASM, one thread) behind the engine host, with the model
  downloaded on demand (progress, abort, SHA-256 gate), the U-Net decoder of FR-012-19 on the watershed engine, and the `onRunInBrowser` adapters of the
  image overlay viewer (web/src/engines/ml, web/src/features/models).
- Export and parity: D-FINE-N (fp32, fp16 gated by mAP50 on the held-out split) and the D1 U-Net (fp32, weight-only int8 that passes the layer-2 mask IoU of
  0.99 where the static QDQ variant measured 0.986 to 0.988), golden bundles of at least 200 inputs, ONNX Runtime CPU references, parity entries.
- D1 browser run 20261205T171013Z-d1-unet-browser: the TRTR scene-group fold 4 U-Net on its 45 held-out real photos (foreground IoU 0.8989), 12 photos with masks.
