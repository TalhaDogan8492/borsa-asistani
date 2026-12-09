import logging

from borsa_asistani.core.logger import ROOT_LOGGER, configure_logging, get_logger


def test_tekrar_kurulumda_handler_cogalmaz():
    configure_logging("INFO")
    logger = configure_logging("DEBUG")
    assert len(logger.handlers) == 1
    assert logger.level == logging.DEBUG


def test_dosyaya_yazar(tmp_path):
    logger = configure_logging("INFO", log_dir=tmp_path / "logs")
    get_logger("test").info("merhaba")
    for handler in logger.handlers:
        handler.flush()
    assert "merhaba" in (tmp_path / "logs" / "borsa.log").read_text(encoding="utf-8")
    configure_logging("INFO")  # dosyayı serbest bırak (Windows'ta silinebilsin)


def test_get_logger_kok_altina_baglar():
    assert get_logger("data.bist").name == f"{ROOT_LOGGER}.data.bist"
    assert get_logger(f"{ROOT_LOGGER}.cli").name == f"{ROOT_LOGGER}.cli"
