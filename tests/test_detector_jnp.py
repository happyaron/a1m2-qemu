import unittest

from vm import detector_jnp as jnp


class DetectorJnpTests(unittest.TestCase):
    routes = bytes(index | (2 << 6) for index in range(jnp.PLANES))
    thresholds = bytes((139, 44, 22, 174))

    def test_threshold_groups_and_peak_word_order(self):
        primary = bytearray(jnp.PLANES * jnp.PITCH)
        primary[0:4] = bytes((22, 22, 0, 21))
        primary[jnp.PITCH + 2 * jnp.WIDTH + 4] = 80
        primary[2 * jnp.PITCH] = 138
        routes = self.routes[:2] + bytes((2,)) + self.routes[3:]
        counts, words = jnp.produce(primary, routes, self.thresholds)
        self.assertEqual(counts, bytes((1, 1)) + bytes(22))
        self.assertEqual(words, [(5 << 26) | (32 << 13) | 32,
                                 (20 << 26) | (288 << 13) | 160])

    def test_joined_plateau_with_higher_neighbor_is_not_a_peak(self):
        plane = bytearray(jnp.PITCH)
        plane[0:5] = bytes((30, 30, 30, 30, 31))
        self.assertEqual(jnp.local_maxima(plane, 22), [(31, 4)])

    def test_cap_matches_native_five_bit_count(self):
        plane = bytearray(jnp.PITCH)
        for y in range(0, jnp.HEIGHT, 2):
            for x in range(0, jnp.WIDTH, 2):
                plane[y * jnp.WIDTH + x] = 32
        self.assertEqual(len(jnp.local_maxima(plane, 22)), 31)
