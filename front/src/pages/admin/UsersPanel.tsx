import { Button } from '../../components/Button';
import { AdminHeading } from './AdminHeading';
import type { Dispatch, SetStateAction } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { DataTable } from '../../components/DataTable';
import { ROLES, type UserGroup, type User } from './types';
import { groupPath, roleLabel } from './OrganizationPanel';

export type UsersPanelProps = {
  users: User[];
  filteredUsers: User[];
  userGroups: UserGroup[];
  columns: ColumnDef<User>[];
  loading: boolean;
  search: string;
  roleFilter: string;
  statusFilter: string;
  groupFilter: string;
  setSearch: Dispatch<SetStateAction<string>>;
  setRoleFilter: Dispatch<SetStateAction<string>>;
  setStatusFilter: Dispatch<SetStateAction<string>>;
  setGroupFilter: Dispatch<SetStateAction<string>>;
  setSelectedUser: Dispatch<SetStateAction<User | null>>;
  setShowCreateUser: Dispatch<SetStateAction<boolean>>;
  onRefresh: () => Promise<void>;
};

export function UsersPanel(props: UsersPanelProps) {
  const {
    users,
    filteredUsers,
    userGroups,
    columns,
    loading,
    search,
    roleFilter,
    statusFilter,
    groupFilter,
    setSearch,
    setRoleFilter,
    setStatusFilter,
    setGroupFilter,
    setShowCreateUser,
    onRefresh,
  } = props;
  return (
    <div className="admin-tab-panel">
      <div className="admin-stack">
        <AdminHeading
          title="User management"
          description="Manage accounts. Roles come from group memberships, managed in Organization."
          refresh={onRefresh}
          loading={loading}
        >
          <Button onClick={() => setShowCreateUser(true)}>Add user</Button>
        </AdminHeading>
        <div className="admin-user-filters" role="search" aria-label="Filter users">
          <label>
            Search
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Name or username"
            />
          </label>
          <label>
            Role
            <select value={roleFilter} onChange={(event) => setRoleFilter(event.target.value)}>
              <option value="">All roles</option>
              {ROLES.map((role) => (
                <option key={role} value={role}>
                  {roleLabel(role)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Status
            <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
              <option value="">All statuses</option>
              <option value="active">Active</option>
              <option value="locked">Locked</option>
              <option value="disabled">Disabled</option>
            </select>
          </label>
          <label>
            Group
            <select value={groupFilter} onChange={(event) => setGroupFilter(event.target.value)}>
              <option value="">All groups</option>
              {userGroups.map((group) => (
                <option key={group.id} value={group.id}>
                  {groupPath(userGroups, group)}
                </option>
              ))}
            </select>
          </label>
          <div className="admin-user-filter-actions">
            <span>
              {filteredUsers.length} of {users.length} users
            </span>
            <button
              type="button"
              disabled={!search && !roleFilter && !statusFilter && !groupFilter}
              onClick={() => {
                setSearch('');
                setRoleFilter('');
                setStatusFilter('');
                setGroupFilter('');
              }}
            >
              Clear
            </button>
          </div>
        </div>
        <div className="admin-table-area">
          <DataTable
            columns={columns}
            data={filteredUsers}
            getRowId={(user) => user.id}
            loading={loading}
            emptyMessage={users.length ? 'No users match the filters' : 'No users'}
          />
        </div>
      </div>
    </div>
  );
}
