"""Silme kapısı: tar --remove-files, rsync --delete* ve docker/podman silme komutları."""
from pathlib import Path
import sys
import unittest

KAPI_DIZIN = str(Path(__file__).resolve().parents[1] / 'extras' / 'silme-kapisi')
if KAPI_DIZIN not in sys.path:
    sys.path.insert(0, KAPI_DIZIN)

import kapi  # noqa: E402


class ArchiveContainerSilmeTest(unittest.TestCase):
    def test_tar_ve_rsync_yikici_bayraklari_durur(self):
        komutlar = [
            'tar --remove-files -czf a.tar.gz dir/',
            'tar -czf a.tar.gz --remove-files dir/',
            'rsync -av --delete src/ dst/',
            'rsync -av --delete-before src/ dst/',
            'rsync -av --delete-during src/ dst/',
            'rsync -av --delete-delay src/ dst/',
            'rsync -av --delete-after src/ dst/',
            'rsync -av --delete-excluded src/ dst/',
            'rsync -av --del src/ dst/',
            'rsync -av --remove-source-files src/ dst/',
            'rsync -av --remove-sent-files src/ dst/',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, '/home/user/proj'))

    def test_tar_ve_rsync_guvenli_ve_deneme_kipi_serbest(self):
        komutlar = [
            'tar -cf a.tar dir/',
            'tar -czf a.tar.gz -- --remove-files',
            'rsync -av src/ dst/',
            'rsync -avn --delete src/ dst/',
            'rsync -av --dry-run --delete src/ dst/',
            'rsync -av --dry-run --remove-source-files src/ dst/',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, '/home/user/proj'))

    def test_docker_ve_podman_silme_komutlari_durur(self):
        komutlar = [
            'docker rm -f web',
            'docker rmi -f myimg',
            'docker volume rm prod-data',
            'docker volume prune -f',
            'docker system prune -af --volumes',
            'docker container rm web',
            'docker container prune -f',
            'docker image rm myimg',
            'docker image prune -af',
            'docker network rm net1',
            'docker network prune -f',
            'docker builder prune -af',
            'podman rm -f web',
            'podman rmi -f myimg',
            'podman volume rm db-vol',
            'podman volume prune -f',
            'podman system prune -af',
            'docker --context prod volume rm db-vol',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, '/home/user/proj'))

    def test_docker_ve_podman_okuma_komutlari_serbest(self):
        komutlar = [
            'docker ps',
            'docker volume ls',
            'docker image ls',
            'docker rm --help',
            'podman volume ls',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, '/home/user/proj'))


if __name__ == '__main__':
    unittest.main()
