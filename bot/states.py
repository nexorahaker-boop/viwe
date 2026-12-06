from aiogram.fsm.state import State, StatesGroup


class AddAccount(StatesGroup):
    waiting_phone        = State()
    waiting_code         = State()
    waiting_password     = State()
    waiting_session      = State()
    waiting_session_file = State()
    waiting_session_zip  = State()


class GetLoginCode(StatesGroup):
    waiting_phone = State()


class SetShiftTiming(StatesGroup):
    waiting_range = State()


class SetGroup(StatesGroup):
    waiting_id = State()


class SetGroup2(StatesGroup):
    waiting_id = State()


class UseMembers(StatesGroup):
    waiting_start_bot_link  = State()
    waiting_join_group_link = State()
    waiting_join_count      = State()                             


class StartBotWizard(StatesGroup):
    waiting_bot_link   = State()                           
    waiting_fj_links   = State()                                           
    waiting_acc_count  = State()                         
    waiting_leave_days = State()                     


class FixedChannel(StatesGroup):
    waiting_link    = State()                               
    waiting_confirm = State()                                


class EditProfiles(StatesGroup):
    waiting_names       = State()                                  
    waiting_bios        = State()                                 
    waiting_usernames   = State()                                      
    waiting_photos_zip  = State()                                    
    waiting_group_photos_zip = State()                                           
