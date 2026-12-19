"""Süreye göre tahmin modelleri (Faz 9).

- `features`: depodaki fiyat, kıyaslama ve etken serilerinden modelin girdileri ve hedefleri
- `model`: LightGBM modelleri (endeksi geçme olasılığı + getiri aralığı), kaydetme/yükleme
- `validation`: yıl yıl ileri yürüyen deneme, isabet ölçüleri ve başarı ölçütü
- `records`: günlük tahminlerin kaydı ve süresi dolunca puanlanması
"""
