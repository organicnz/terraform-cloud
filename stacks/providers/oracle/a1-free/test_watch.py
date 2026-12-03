import copy
import unittest
from watch import validate_plan, fleet_from_state


class PlanGuardTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'resource_changes': [{
            'address': 'oci_core_instance.site[0]', 'mode': 'managed',
            'type': 'oci_core_instance', 'change': {'actions': ['create'], 'after': {
                'shape': 'VM.Standard.A1.Flex',
                'shape_config': [{'ocpus': 2, 'memory_in_gbs': 12}],
                'source_details': [{'boot_volume_size_in_gbs': '100'}],
            }},
        }]}

    def test_provider_string_disk_size_is_accepted(self):
        validate_plan(self.plan)

    def test_amd_micro_without_flexible_shape_config_is_accepted(self):
        after = self.plan['resource_changes'][0]['change']['after']
        after['shape'] = 'VM.Standard.E2.1.Micro'
        after['shape_config'] = []
        after['source_details'][0]['boot_volume_size_in_gbs'] = '50'
        self.plan['resource_changes'][0]['address'] = 'oci_core_instance.micro[0]'
        validate_plan(self.plan)

    def test_paid_shape_is_rejected(self):
        self.plan['resource_changes'][0]['change']['after']['shape'] = 'VM.Standard.E4.Flex'
        with self.assertRaises(RuntimeError):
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

    def test_multiple_simultaneous_launches_are_rejected(self):
        self.plan['resource_changes'].append(copy.deepcopy(self.plan['resource_changes'][0]))
        with self.assertRaises(RuntimeError):
            validate_plan(self.plan)

    def test_expensive_disk_performance_is_rejected(self):
        self.plan['resource_changes'][0]['change']['after']['source_details'][0]['boot_volume_vpus_per_gb'] = '30'
        with self.assertRaises(RuntimeError):
            validate_plan(self.plan)

    def test_existing_partial_fleet_is_preserved(self):
        state = {'resources': [
            {'mode': 'managed', 'type': 'oci_core_instance', 'name': 'site', 'instances': [
                {'attributes': {'id': 'a1-id', 'availability_domain': 'AD-3'}}]},
            {'mode': 'managed', 'type': 'oci_core_instance', 'name': 'micro', 'instances': [
                {'attributes': {'id': 'micro-id', 'availability_domain': 'AD-1'}}]},
        ]}
        fleet = fleet_from_state(state)
        self.assertEqual(fleet['a1_domain'], 'AD-3')
        self.assertEqual(fleet['micro_count'], 1)
        self.assertEqual(fleet['micro_domain'], 'AD-1')
        self.assertEqual(fleet['ids'], {'a1-id', 'micro-id'})
        state['resources'][0]['instances'][0]['status'] = 'tainted'
        with self.assertRaises(RuntimeError):
            fleet_from_state(state)


if __name__ == '__main__':
    unittest.main()
