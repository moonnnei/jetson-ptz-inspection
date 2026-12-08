import copy
import unittest
from preset_patrol import preset_plan,validate_preset
from view_references import entries_for,install_entries,select_reference
import test_preset_patrol as fixtures


class ViewReferenceTests(unittest.TestCase):
    setUp=fixtures.PresetPlanTests.setUp
    tearDown=fixtures.PresetPlanTests.tearDown
    commission_all=fixtures.PresetPlanTests.commission_all

    def prepare(self):
        state=self.commission_all()
        plan=preset_plan(state,self.map_id,self.anchor,'cache-test',patrol_mode='daily')
        target=plan['stops'][0]
        point=next(v['pose'] for v in plan['shared_views'] if target['id'] in v['members'])
        ref=target['reference']
        row=dict(instrument_id=target['id'],status='captured',reference_basis='original',matching_fresh_observations=2,
            quality=dict(accepted=True),image=ref['image'],image_sha256=ref['sha256'],bbox=ref['bbox'],
            pose=dict(point),captured_at='2026-10-29T00:00:00+00:00',capture_id='fresh-1')
        return state,plan,target,point,row

    def test_two_direct_fresh_observations_can_supply_a_same_view_reference(self):
        state,plan,target,point,row=self.prepare()
        entries=entries_for(plan,[row],'job-test',True);self.assertEqual(len(entries),1)
        install_entries(self.store,plan,entries)
        selected=select_reference(self.store.snapshot(),plan,target,point)
        self.assertEqual(selected['reference_depth'],1)
        self.assertEqual(selected['sha256'],row['image_sha256'])
        self.assertEqual(self.store.snapshot()['instruments'][0]['commissioning'],state['instruments'][0]['commissioning'])

    def test_cached_results_cannot_generate_another_reference_hop(self):
        state,plan,target,point,row=self.prepare();row['reference_basis']='cached'
        self.assertEqual(entries_for(plan,[row],'job-test',True),[])

    def test_direct_proof_can_supply_the_single_preset_pose_in_both_modes(self):
        state,plan,target,point,row=self.prepare();row['pose']=dict(target['pose'])
        install_entries(self.store,plan,entries_for(plan,[row],'job-preset-test',True))
        for mode in ('daily','demo'):
            prepared=preset_plan(self.store.snapshot(),self.map_id,self.anchor,'pose-cache',patrol_mode=mode)
            selected=next(t for t in prepared['stops'] if t['id']==target['id'])
            self.assertEqual(selected['pose_reference']['sha256'],row['image_sha256'])
            self.assertEqual(selected['pose_reference']['reference_depth'],1)
        row['reference_basis']='original';row['matching_fresh_observations']=1
        self.assertEqual(entries_for(plan,[row],'job-test',True),[])

    def test_scene_original_proof_and_photo_proof_hash_are_required(self):
        state,plan,target,point,row=self.prepare();entries=entries_for(plan,[row],'job-test',True)
        state['capture_view_references']=entries
        wrong=copy.deepcopy(target);wrong['capture_result_fingerprint']='changed'
        self.assertIsNone(select_reference(state,plan,wrong,point))
        changed=copy.deepcopy(plan);changed['scene_binding']='changed'
        self.assertIsNone(select_reference(state,changed,target,point))
        state['capture_view_references'][0]['proof']['bbox'][0]+=10
        self.assertIsNone(select_reference(state,plan,target,point))

    def test_changed_view_and_unconfirmed_stop_cannot_supply_a_reference(self):
        state,plan,target,point,row=self.prepare()
        self.assertEqual(entries_for(plan,[row],'job-test',False),[])
        state['capture_view_references']=entries_for(plan,[row],'job-test',True)
        self.assertIsNone(select_reference(state,plan,target,dict(point,pan=point['pan']+1.)))

    def test_reference_selection_is_bound_to_the_job_plan(self):
        state,plan,target,point,row=self.prepare();install_entries(self.store,plan,entries_for(plan,[row],'job-test',True))
        state=self.store.snapshot();prepared=preset_plan(state,self.map_id,self.anchor,'immutable',patrol_mode='daily')
        self.assertTrue(any(t.get('view_reference') for t in prepared['stops']))
        self.assertEqual(validate_preset(prepared,state),prepared)
        state['capture_view_references']=[]
        with self.assertRaises(ValueError):validate_preset(prepared,state)

    def test_validation_rebuild_is_read_only_including_nested_history_and_references(self):
        state,plan,target,point,row=self.prepare()
        state['jobs'].append(dict(id='history',status='completed',results=[dict(values=list(range(500)))]))
        original=copy.deepcopy(state)
        self.assertEqual(validate_preset(plan,state),plan)
        self.assertEqual(state,original)
        changed=copy.deepcopy(plan);changed['pan_limits'][0]+=1
        with self.assertRaises(ValueError):validate_preset(changed,state)
        self.assertEqual(state,original)

    def test_display_name_change_keeps_the_verified_view_reference(self):
        state,plan,target,point,row=self.prepare()
        install_entries(self.store,plan,entries_for(plan,[row],'job-test',True))
        current=self.store.snapshot()
        self.store.rename_instrument(current['revision'],target['id'],'主电压表')
        renamed=self.store.snapshot()
        prepared=preset_plan(renamed,self.map_id,self.anchor,'renamed',patrol_mode='daily')
        selected=next(t for t in prepared['stops'] if t['id']==target['id'])
        self.assertEqual(selected['view_reference']['sha256'],row['image_sha256'])


if __name__=='__main__':unittest.main()
