"""The ComfyUI node link survives a copy from another drive."""

import os
import tempfile
import unittest

from launch_with_comfy import BASE_DIR, ensure_vid_custom_nodes


SOURCE = os.path.join(BASE_DIR, "comfy_nodes", "vid_pipeline")


class CustomNodeLinkTests(unittest.TestCase):
    def test_empty_leftover_directory_becomes_the_app_junction(self):
        with tempfile.TemporaryDirectory() as install:
            target = os.path.join(install, "custom_nodes", "vid_pipeline")
            os.makedirs(target)
            ensure_vid_custom_nodes(install)
            self.assertTrue(os.path.samefile(SOURCE, target))

    def test_existing_junction_is_left_in_place(self):
        with tempfile.TemporaryDirectory() as install:
            ensure_vid_custom_nodes(install)
            ensure_vid_custom_nodes(install)
            target = os.path.join(install, "custom_nodes", "vid_pipeline")
            self.assertTrue(os.path.samefile(SOURCE, target))

    def test_a_real_node_folder_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as install:
            target = os.path.join(install, "custom_nodes", "vid_pipeline")
            os.makedirs(target)
            with open(os.path.join(target, "keep.py"), "w", encoding="utf-8") as handle:
                handle.write("keep\n")
            with self.assertRaises(FileExistsError):
                ensure_vid_custom_nodes(install)
            self.assertTrue(os.path.isfile(os.path.join(target, "keep.py")))


if __name__ == "__main__":
    unittest.main()
