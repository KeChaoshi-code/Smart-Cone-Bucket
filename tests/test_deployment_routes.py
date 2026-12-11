"""Firmware route conversion and evidence-based turn progress; no database."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.core.errors import APIError
from app.services.deployment_routes import normalize_turns,route,distance_progress,observe_turns,schematic_pose,stored_turns


class DeploymentRouteTests(unittest.TestCase):
    def test_turn_alias_empty_and_case_normalization(self):
        turn={'dir':'LEFT','atM':2}
        expected=[{'dir':'left','atM':2.0,'deg':90.0}]
        self.assertEqual(normalize_turns(None,turn,6),expected)
        self.assertEqual(normalize_turns([],turn,6),expected)
        for empty in ([],None):self.assertEqual(normalize_turns(empty,None,6),[])
        self.assertEqual(stored_turns({'metadata':{'L':6,'turn':turn}}),expected)
        self.assertEqual(stored_turns({'metadata':{'L':6}}),[])

    def test_invalid_turns_never_normalize_to_a_straight_route(self):
        cases=[({},None),('left',None),([None],None),([1],None),([{}],None),
            ([{'dir':'forward','atM':1}],None),([{'dir':'left','atM':True}],None),
            ([{'dir':'left','atM':'1'}],None),([{'dir':'left','atM':float('inf')}],None),
            ([{'dir':'left','atM':float('nan')}],None),([{'dir':'left','atM':.15}],None),
            ([{'dir':'left','atM':0}],None),([{'dir':'left','atM':6}],None),
            ([{'dir':'left','atM':1,'deg':45}],None),([{'dir':'left','atM':1,'deg':True}],None),
            ([{'dir':'left','atM':2},{'dir':'right','atM':1}],None),
            ([{'dir':'left','atM':1},{'dir':'right','atM':1}],None),
            ([{'dir':'left','atM':1}],{'dir':'right','atM':2}),
            ([{'dir':'left','atM':i/10} for i in range(1,7)],None)]
        for turns,turn in cases:
            with self.subTest(turns=turns),self.assertRaises(APIError) as caught:
                normalize_turns(turns,turn,6)
            self.assertEqual((caught.exception.status,caught.exception.code),(400,'invalid_turn'))

    def test_complete_route_and_target_exactly_at_turn(self):
        turns=normalize_turns([{'dir':'left','atM':2},{'dir':'right','atM':4}],None,6)
        self.assertEqual(route(6,turns),[{'action':'forward','value':200},{'action':'left','value':90},
            {'action':'forward','value':200},{'action':'right','value':90},{'action':'forward','value':200}])
        self.assertEqual(route(2,turns),[{'action':'forward','value':200}])
        self.assertEqual(route(4,turns),[{'action':'forward','value':200},{'action':'left','value':90},{'action':'forward','value':200}])
        self.assertEqual(route(6,[]),[{'action':'forward','value':500},{'action':'forward','value':100}])

    def test_five_turns_and_long_example_are_rejected_before_delivery(self):
        turns=normalize_turns([{'dir':'left','atM':i/10} for i in range(1,6)],None,.6)
        with self.assertRaises(APIError) as caught:route(.6,turns)
        self.assertEqual(caught.exception.code,'route_budget_exceeded')
        self.assertEqual(caught.exception.detail['requiredBudgetMs'],127100)
        self.assertEqual(len(route(.6,turns[:4])),9)
        with self.assertRaises(APIError):route(12,normalize_turns([{'dir':'left','atM':4},{'dir':'right','atM':8}],None,12))

    def node(self):
        turns=normalize_turns([{'dir':'left','atM':2},{'dir':'right','atM':4}],None,6)
        return {'steps':route(6,turns),'task_id':'a'*32,'task_revision':1,'targetM':6,'target_device_code':'MASTER'}

    def raw(self,index,percent,**extra):
        return {'deployment_id':'a'*32,'task_revision':1,'deployment_step':index,'step_progress_percent':percent,**extra}

    def test_turn_progress_does_not_add_distance_and_rejects_wrong_identity(self):
        node=self.node()
        self.assertEqual(distance_progress(node,self.raw(2,50)),(2,True,'device_step_progress'))
        self.assertEqual(distance_progress(node,self.raw(3,50)),(3,True,'device_step_progress'))
        self.assertEqual(distance_progress(node,self.raw(4,100)),(4,True,'device_step_progress'))
        self.assertEqual(distance_progress(node,self.raw(5,25)),(4.5,True,'device_step_progress'))
        for raw in (self.raw(3,50,task_revision=2),self.raw(3,101),self.raw(3,True),self.raw(0,20)):
            self.assertEqual(distance_progress(node,raw),(0,False,'not_available'))

    def test_passing_multiple_turns_records_each_once_and_never_rewinds(self):
        data={'metadata':{'L':6,'turns':[{'dir':'left','atM':2},{'dir':'right','atM':4}]},'nodes':[self.node()]}
        observe_turns(data,[self.raw(5,1)],timestamp=10)
        self.assertEqual(data['nodes'][0]['nextTurnIndex'],2)
        self.assertEqual([x['headingDeg'] for x in data['turn_history']],[270,0])
        self.assertEqual([x['atM'] for x in data['turn_history']],[2,4])
        for raw in (self.raw(5,1),self.raw(3,10),self.raw(5,90)):
            observe_turns(data,[raw],timestamp=20)
        self.assertEqual(len(data['turn_history']),2)

    def test_route_estimate_matches_polyline_and_reports_partial_encoder_turn(self):
        node=self.node()
        pose=schematic_pose(node,self.raw(2,50))
        self.assertEqual(pose['pos'],{'x':0,'y':2})
        self.assertEqual(pose['headingDeg'],315)
        node['result']='arrived'
        self.assertEqual(schematic_pose(node,{})['pos'],{'x':-2,'y':4})
        self.assertFalse(schematic_pose(node,{})['poseMeasured'])
        node['pose_uncertain']=True
        self.assertIsNone(schematic_pose(node,{}))
        turns=normalize_turns([{'dir':'left','atM':2},{'dir':'left','atM':4}],None,8)
        self.assertEqual(schematic_pose({'steps':route(8,turns),'task_id':'b','result':'arrived'}, {})['pos'],{'x':-2,'y':-2})


if __name__=='__main__':unittest.main()
