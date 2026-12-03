import copy
import unittest
from watch import validate_plan


class PlanGuardTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'resource_changes': [{
            'address': 'oci_core_instance.site[0]', 'mode': 'managed',
            'type': 'oci_core_instance', 'change': {'actions': ['create'], 'after': {
                'shape': 'VM.Standard.A1.Flex',
                'shape_config': [{'ocpus': 2, 'memory_in_gbs': 12}],
                'source_details': [{'boot_volume_size_in_gbs': '50'}],
            }},
        }]}

    def test_provider_string_disk_size_is_accepted(self):
        validate_plan(self.plan)

    def test_paid_size_is_rejected(self):
        self.plan['resource_changes'][0]['change']['after']['shape_config'][0]['ocpus'] = 4
        with self.assertRaises(RuntimeError):
            validate_plan(self.plan)

    def test_update_delete_and_replacement_are_rejected(self):
        for actions in [['update'], ['delete'], ['delete', 'create']]:
            plan = copy.deepcopy(self.plan)
            plan['resource_changes'][0]['change']['actions'] = actions
            with self.subTest(actions=actions), self.assertRaises(RuntimeError):
                validate_plan(plan)

    def test_unexpected_resource_is_rejected(self):
        self.plan['resource_changes'][0]['type'] = 'oci_core_nat_gateway'
        with self.assertRaises(RuntimeError):
            validate_plan(self.plan)


if __name__ == '__main__':
    unittest.main()
